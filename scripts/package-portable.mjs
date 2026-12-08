// SPDX-License-Identifier: GPL-3.0-or-later
import { createHash } from "node:crypto";
import { existsSync, lstatSync, readFileSync, realpathSync } from "node:fs";
import { copyFile, cp, mkdir, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { arch, platform } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { spawnSync } from "node:child_process";

const ROOT = resolve(import.meta.dirname, "..");
const ALL_MODULES = ["viewer", "gim", "registration", "streaming", "merge", "editor"];
const WORKER_MODULES = new Set(["registration", "streaming", "editor"]);
const NODE_MODULES = new Set(["registration", "streaming", "merge", "editor"]);
const COPC_MODULES = new Set(["viewer"]);

function parseArgs(argv) {
  const options = {
    modulesRaw: "all",
    outputDir: join(ROOT, "output", "portable"),
    name: "",
    zip: true,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--modules" && i + 1 < argv.length) {
      options.modulesRaw = argv[++i];
    } else if (arg.startsWith("--modules=")) {
      options.modulesRaw = arg.slice("--modules=".length);
    } else if (arg === "--output" && i + 1 < argv.length) {
      options.outputDir = resolve(ROOT, argv[++i]);
    } else if (arg.startsWith("--output=")) {
      options.outputDir = resolve(ROOT, arg.slice("--output=".length));
    } else if (arg === "--name" && i + 1 < argv.length) {
      options.name = argv[++i];
    } else if (arg.startsWith("--name=")) {
      options.name = arg.slice("--name=".length);
    } else if (arg === "--no-zip") {
      options.zip = false;
    } else if (arg === "--help" || arg === "-h") {
      console.log([
        "Usage: node scripts/package-portable.mjs [options]",
        "",
        "Options:",
        `  --modules <list>   Comma-separated modules or 'all' (default: all)`,
        `                     Available: ${ALL_MODULES.join(", ")}`,
        "  --output <dir>     Output directory (default: output/portable)",
        "  --name <name>      Bundle folder & zip base name",
        "  --no-zip           Skip zip archive creation",
      ].join("\n"));
      process.exit(0);
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }

  let modules;
  const trimmed = options.modulesRaw.trim().toLowerCase();
  if (!trimmed || trimmed === "all") {
    modules = [...ALL_MODULES];
  } else {
    const requested = trimmed.split(",").map((s) => s.trim()).filter(Boolean);
    const invalid = requested.filter((m) => !ALL_MODULES.includes(m));
    if (invalid.length > 0) {
      throw new Error(`Invalid module(s): ${invalid.join(", ")}. Valid modules: ${ALL_MODULES.join(", ")}`);
    }
    modules = [...new Set(requested)];
    if (modules.length === 0) {
      throw new Error("At least one module must be selected.");
    }
  }

  const isAll = modules.length === ALL_MODULES.length;
  return { ...options, modules, isAll };
}

function runCommand(command, args, options = {}) {
  const result = spawnSync(command, args, { cwd: ROOT, stdio: "inherit", shell: false, ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} ${args.join(" ")} failed with exit code ${result.status}`);
}

async function findPythonDistribution() {
  const pythonRoot = join(ROOT, ".tools", "python");
  if (!existsSync(pythonRoot)) {
    throw new Error("Local Python runtime not found (.tools/python). Run pnpm run setup:local first.");
  }
  const entries = await readdir(pythonRoot, { withFileTypes: true });
  const candidates = [];
  for (const entry of entries) {
    if (!entry.name.startsWith("cpython-3.12")) continue;
    const full = join(pythonRoot, entry.name);
    const lstat = lstatSync(full);
    if (lstat.isDirectory() && !lstat.isSymbolicLink() && existsSync(join(full, "python.exe"))) {
      candidates.push(full);
    }
  }
  if (candidates.length === 0) {
    throw new Error("No concrete CPython 3.12 directory found under .tools/python.");
  }
  candidates.sort();
  return candidates[candidates.length - 1];
}

async function copyPortablePython(destDir) {
  const pythonDist = await findPythonDistribution();
  const sitePackages = join(ROOT, ".venv", "Lib", "site-packages");
  if (!existsSync(sitePackages)) {
    throw new Error("Local .venv/Lib/site-packages not found. Run pnpm run setup:local first.");
  }

  console.log(`[package] Copying portable Python from ${basename(pythonDist)}...`);
  const skipTop = new Set(["include", "libs", "tcl", "Tools", "Scripts", "BUILD", "EXTERNALLY-MANAGED"]);
  await mkdir(destDir, { recursive: true });
  for (const entry of await readdir(pythonDist, { withFileTypes: true })) {
    if (skipTop.has(entry.name)) continue;
    const src = join(pythonDist, entry.name);
    const dst = join(destDir, entry.name);
    await cp(src, dst, {
      recursive: true,
      dereference: true,
      filter: (sourcePath) => {
        const rel = sourcePath.slice(pythonDist.length).replaceAll("\\", "/");
        if (rel.includes("/__pycache__") || rel.endsWith(".pyc") || rel.endsWith(".pyo")) return false;
        if (rel.startsWith("/Lib/test") || rel.startsWith("/Lib/idlelib") || rel.startsWith("/Lib/tkinter") || rel.startsWith("/Lib/ensurepip")) {
          return false;
        }
        return true;
      },
    });
  }

  console.log("[package] Merging site-packages into portable Python...");
  const destSitePackages = join(destDir, "Lib", "site-packages");
  await mkdir(destSitePackages, { recursive: true });
  await cp(sitePackages, destSitePackages, {
    recursive: true,
    dereference: true,
    filter: (sourcePath) => {
      const normalized = sourcePath.replaceAll("\\", "/");
      if (normalized.includes("/__pycache__") || normalized.endsWith(".pyc") || normalized.endsWith(".pyo")) return false;
      return true;
    },
  });

  // Quick verification of bundled Python + core packages.
  runCommand(join(destDir, "python.exe"), ["-c", "import fastapi, uvicorn, pyproj, boto3; print('[verify] Portable Python OK:', pyproj.__version__)"]);
}

function resolvePackageDir(pkgName, fromDir) {
  let current = fromDir;
  while (true) {
    const candidate = join(current, "node_modules", ...pkgName.split("/"));
    if (existsSync(join(candidate, "package.json"))) {
      return realpathSync(candidate);
    }
    const parent = dirname(current);
    if (parent === current) break;
    current = parent;
  }
  const rootCandidate = join(ROOT, "node_modules", ...pkgName.split("/"));
  if (existsSync(join(rootCandidate, "package.json"))) {
    return realpathSync(rootCandidate);
  }
  return null;
}

async function copySplatTransformRuntime(destNodeDir) {
  console.log("[package] Copying Node.js runtime and @playcanvas/splat-transform...");
  await mkdir(destNodeDir, { recursive: true });
  await copyFile(process.execPath, join(destNodeDir, "node.exe"));

  const destModules = join(destNodeDir, "node_modules");
  await mkdir(destModules, { recursive: true });

  const visited = new Map();
  const queue = [{ name: "@playcanvas/splat-transform", from: ROOT }];

  while (queue.length > 0) {
    const { name, from } = queue.shift();
    if (visited.has(name)) continue;
    const realDir = resolvePackageDir(name, from);
    if (!realDir) {
      throw new Error(`Could not resolve Node dependency '${name}' from ${from}`);
    }
    visited.set(name, realDir);

    const targetDir = join(destModules, ...name.split("/"));
    await mkdir(dirname(targetDir), { recursive: true });
    await cp(realDir, targetDir, {
      recursive: true,
      dereference: true,
      filter: (sourcePath) => {
        const rel = sourcePath.slice(realDir.length).replaceAll("\\", "/");
        if (rel === "/node_modules" || rel.startsWith("/node_modules/")) return false;
        return true;
      },
    });

    const pkg = JSON.parse(readFileSync(join(realDir, "package.json"), "utf8"));
    const deps = { ...(pkg.dependencies || {}), ...(pkg.optionalDependencies || {}) };
    for (const depName of Object.keys(deps)) {
      if (!visited.has(depName)) {
        queue.push({ name: depName, from: realDir });
      }
    }
  }

  console.log(`[package] Bundled Node packages: ${[...visited.keys()].join(", ")}`);
  const bundledCli = join(destModules, "@playcanvas", "splat-transform", "bin", "cli.mjs");
  runCommand(join(destNodeDir, "node.exe"), [bundledCli, "--version"]);
}

async function copyWorker(destBinDir) {
  const prebuiltDir = join(ROOT, "runtime-bin", "win32-x64");
  const binary = join(prebuiltDir, "registration_worker.exe");
  const manifestPath = join(prebuiltDir, "manifest.json");
  if (!existsSync(binary) || !existsSync(manifestPath)) {
    throw new Error("Prebuilt C++ worker missing under runtime-bin/win32-x64. Run pnpm run build:native first.");
  }
  const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
  const hash = createHash("sha256").update(await readFile(binary)).digest("hex");
  if (hash !== manifest.worker_sha256) {
    throw new Error("Prebuilt registration_worker.exe SHA-256 verification failed.");
  }
  console.log("[package] Copying prebuilt C++ workers...");
  await mkdir(destBinDir, { recursive: true });
  await copyFile(binary, join(destBinDir, "registration_worker.exe"));
  await copyFile(manifestPath, join(destBinDir, "manifest.json"));
  for (const extraName of [
    "gaussian_merge_worker.exe",
    "gaussian_lod_worker.exe",
    "gaussian_sog_worker.exe",
  ]) {
    const extraSrc = join(prebuiltDir, extraName);
    if (!existsSync(extraSrc)) {
      throw new Error(`Prebuilt C++ worker missing under runtime-bin/win32-x64: ${extraName}. Run pnpm run build:native first.`);
    }
    await copyFile(extraSrc, join(destBinDir, extraName));
  }
}

async function copyCopcRuntime(destCopcDir) {
  const copcSource = join(ROOT, ".tools", "copc");
  const pdalExe = join(copcSource, "Library", "bin", "pdal.exe");
  if (!existsSync(pdalExe)) {
    throw new Error("Local PDAL/COPC runtime not found (.tools/copc/Library/bin/pdal.exe). Run pnpm run setup:local first.");
  }
  console.log("[package] Copying PDAL/COPC runtime...");
  await cp(copcSource, destCopcDir, {
    recursive: true,
    dereference: true,
    filter: (sourcePath) => {
      const rel = sourcePath.slice(copcSource.length).replaceAll("\\", "/");
      if (rel.startsWith("/conda-meta")) return false;
      return true;
    },
  });
}

async function buildFrontend(modules, destStaticDir) {
  console.log(`[package] Building web frontend (modules: ${modules.join(",")})...`);
  const viteCli = join(ROOT, "node_modules", "vite", "bin", "vite.js");
  const env = {
    ...process.env,
    VITE_ENABLED_MODULES: modules.join(","),
  };
  runCommand(
    process.execPath,
    [viteCli, "build", "--config", "web/vite.config.ts", "--outDir", destStaticDir, "--emptyOutDir"],
    { env },
  );
}

async function copyServiceCode(destServiceDir) {
  console.log("[package] Copying FastAPI backend service...");
  const srcService = join(ROOT, "service");
  await cp(srcService, destServiceDir, {
    recursive: true,
    dereference: true,
    filter: (sourcePath) => {
      const rel = sourcePath.slice(srcService.length).replaceAll("\\", "/");
      if (rel === "/static" || rel.startsWith("/static/")) return false;
      if (rel.includes("/__pycache__") || rel.endsWith(".pyc") || rel.endsWith(".pyo")) return false;
      return true;
    },
  });
}

async function writeRootFiles(stagingDir, modules, versionInfo) {
  const appDir = join(stagingDir, "app");
  await copyFile(join(ROOT, "scripts", "portable", "launcher.py"), join(appDir, "launcher.py"));
  await copyFile(join(ROOT, "scripts", "portable", "cleanup.py"), join(appDir, "cleanup.py"));

  const pkgVersion = versionInfo.app_version || "1.0.0";
  const allModuleMeta = versionInfo.modules || {};
  const moduleVersions = {};
  const moduleLines = [];
  for (const mod of modules) {
    const meta = allModuleMeta[mod] || { name: mod, version: pkgVersion, summary: "" };
    moduleVersions[mod] = {
      name: meta.name || mod,
      version: meta.version || pkgVersion,
    };
    moduleLines.push(`  - ${meta.name || mod} (${mod}) v${meta.version || pkgVersion}`);
  }

  const manifest = {
    name: "Gaussian Vision Portable",
    version: pkgVersion,
    released_at: versionInfo.released_at || "",
    platform: `${platform()}-${arch()}`,
    built_at: new Date().toISOString(),
    modules,
    module_versions: moduleVersions,
  };
  await writeFile(join(appDir, "portable-manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`, "utf8");

  // Clean portable config (omit machine-specific absolute paths)
  const localCfg = JSON.parse(await readFile(join(ROOT, "config", "local.json"), "utf8"));
  const portableCfg = {
    port: localCfg.port ?? 8865,
    source_retention_hours: localCfg.source_retention_hours ?? 24,
    watermark: localCfg.watermark ?? {
      enabled: true,
      text: "ZKMP·GEOSV",
      show_version: true,
    },
  };
  await mkdir(join(stagingDir, "config"), { recursive: true });
  await writeFile(join(stagingDir, "config", "local.json"), `${JSON.stringify(portableCfg, null, 2)}\n`, "utf8");
  await writeFile(
    join(stagingDir, "config", "versions.json"),
    `${JSON.stringify({ app_version: pkgVersion, released_at: versionInfo.released_at || "", modules: moduleVersions }, null, 2)}\n`,
    "utf8",
  );
  await mkdir(join(stagingDir, "runtime"), { recursive: true });

  // Launcher batch script (CRLF, UTF-8)
  const startBat = [
    "@echo off",
    "setlocal",
    "chcp 65001 >nul",
    `title 高斯视界 v${pkgVersion} (Gaussian Vision)`,
    'set "ROOT=%~dp0"',
    '"%ROOT%app\\python\\python.exe" "%ROOT%app\\launcher.py" %*',
    "set EXIT_CODE=%ERRORLEVEL%",
    "if not %EXIT_CODE%==0 (",
    "  echo.",
    "  echo [错误] 程序异常退出，退出码：%EXIT_CODE%",
    "  pause",
    ")",
    "exit /b %EXIT_CODE%",
    "",
  ].join("\r\n");
  await writeFile(join(stagingDir, "启动高斯视界.bat"), startBat, "utf8");

  const cleanupBat = [
    "@echo off",
    "setlocal",
    "chcp 65001 >nul",
    "title 高斯视界 - 缓存与数据清理",
    'set "ROOT=%~dp0"',
    '"%ROOT%app\\python\\python.exe" "%ROOT%app\\cleanup.py" %*',
    "echo.",
    "pause",
    "",
  ].join("\r\n");
  await writeFile(join(stagingDir, "清理缓存数据.bat"), cleanupBat, "utf8");

  const readmeTxt = [
    "高斯视界 (Gaussian Vision) Windows 绿色免安装版",
    "================================================",
    "",
    `整包版本：v${pkgVersion}`,
    "包含模块及版本：",
    ...moduleLines,
    "",
    "一、启动方式",
    "1. 将本压缩包解压到任意英文或中文路径目录（请勿直接在压缩包预览窗口中双击运行）。",
    "2. 双击「启动高斯视界.bat」，服务就绪后会自动打开系统默认浏览器。",
    "3. 若默认端口 8865 已被其他软件占用，程序会自动顺延切换到下一个可用端口，无需手动修改配置。",
    "",
    "二、关闭浏览器后如何重新打开",
    "- 关闭浏览器窗口不会停止后台服务。",
    "- 如需再次打开页面，直接再次双击「启动高斯视界.bat」，或在正在运行的黑色服务窗口中按 Enter 键即可。",
    "- 关闭黑色服务窗口（或按 Ctrl+C）才会彻底停止本地服务。",
    "",
    "三、数据目录与缓存清理",
    "- 所有上传源文件、处理缓存、合并与流式成果、历史记录均保存在当前解压目录的 runtime\\ 文件夹中。",
    "- 如需释放磁盘空间，先关闭服务窗口，再双击「清理缓存数据.bat」，按提示选择：",
    "  [1] 仅清理临时缓存与任务数据（保留 history 历史矩阵记录）",
    "  [2] 彻底清空全部 runtime 数据",
    "",
    "四、自定义端口与保留时间",
    "- 可编辑 config\\local.json 中的 port（默认 8865）和 source_retention_hours（默认 24 小时），保存后重启服务生效。",
    "",
  ].join("\r\n");
  await writeFile(join(stagingDir, "使用说明.txt"), readmeTxt, "utf8");

  for (const legalFile of ["CHANGELOG.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"]) {
    const src = join(ROOT, legalFile);
    if (existsSync(src)) {
      await copyFile(src, join(stagingDir, legalFile));
    }
  }
  const licensesDir = join(ROOT, "LICENSES");
  if (existsSync(licensesDir)) {
    await cp(licensesDir, join(stagingDir, "LICENSES"), { recursive: true });
  }
}

async function createZipArchive(stagingParent, bundleName, zipPath) {
  await rm(zipPath, { force: true });
  console.log(`[package] Creating zip archive: ${zipPath} ...`);
  const tarResult = spawnSync("tar.exe", ["-a", "-c", "-f", zipPath, "-C", stagingParent, bundleName], {
    stdio: "inherit",
    shell: false,
  });
  if (!tarResult.error && tarResult.status === 0 && existsSync(zipPath)) {
    return;
  }
  console.log("[package] tar.exe unavailable, falling back to PowerShell Compress-Archive...");
  runCommand("powershell.exe", [
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    `Compress-Archive -Path '${join(stagingParent, bundleName)}' -DestinationPath '${zipPath}' -Force`,
  ]);
}

async function main() {
  if (platform() !== "win32" || arch() !== "x64") {
    throw new Error(`Portable packaging currently targets win32-x64 (current: ${platform()}-${arch()}).`);
  }

  const options = parseArgs(process.argv.slice(2));
  const pkgJson = JSON.parse(await readFile(join(ROOT, "package.json"), "utf8"));
  const versionsPath = join(ROOT, "config", "versions.json");
  const versionInfo = existsSync(versionsPath)
    ? JSON.parse(await readFile(versionsPath, "utf8"))
    : { app_version: pkgJson.version || "1.0.0", modules: {} };
  const version = versionInfo.app_version || pkgJson.version || "1.0.0";
  const bundleName = options.name || (options.isAll
    ? `GaussianVision-v${version}-win64-portable`
    : `GaussianVision-v${version}-win64-${options.modules.join("-")}`);
  const stagingDir = join(options.outputDir, bundleName);
  const appDir = join(stagingDir, "app");

  console.log(`[package] Target bundle: ${bundleName}`);
  console.log(`[package] Enabled modules: ${options.modules.join(", ")}`);
  console.log(`[package] Staging directory: ${stagingDir}`);

  await rm(stagingDir, { recursive: true, force: true });
  await mkdir(appDir, { recursive: true });

  await copyServiceCode(join(appDir, "service"));
  await buildFrontend(options.modules, join(appDir, "service", "static"));
  await copyPortablePython(join(appDir, "python"));

  const needsWorker = options.modules.some((m) => WORKER_MODULES.has(m));
  const needsNode = options.modules.some((m) => NODE_MODULES.has(m));
  const needsCopc = options.modules.some((m) => COPC_MODULES.has(m));

  if (needsWorker) {
    await copyWorker(join(appDir, "bin"));
  } else {
    console.log("[package] Skipping C++ registration_worker.exe (not required by selected modules).");
  }

  if (needsNode) {
    await copySplatTransformRuntime(join(appDir, "node"));
  } else {
    console.log("[package] Skipping Node.js / splat-transform (not required by selected modules).");
  }

  if (needsCopc) {
    await copyCopcRuntime(join(appDir, "copc"));
  } else {
    console.log("[package] Skipping PDAL/COPC runtime (not required by selected modules).");
  }

  await writeRootFiles(stagingDir, options.modules, versionInfo);

  if (options.zip) {
    const zipPath = join(options.outputDir, `${bundleName}.zip`);
    await createZipArchive(options.outputDir, bundleName, zipPath);
    const info = await stat(zipPath);
    const sizeMb = (info.size / (1024 * 1024)).toFixed(1);
    console.log(`[package] Done! Zip archive: ${zipPath} (${sizeMb} MB)`);
  } else {
    console.log(`[package] Done! Portable directory: ${stagingDir}`);
  }
}

await main();
