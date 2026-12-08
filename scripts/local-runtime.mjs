import { createHash } from "node:crypto";
import { createReadStream, createWriteStream, existsSync } from "node:fs";
import { copyFile, mkdir, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { arch, platform } from "node:os";
import { createServer } from "node:net";
import { dirname, join, relative, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { setTimeout as delay } from "node:timers/promises";

const root = resolve(import.meta.dirname, "..");
const toolsDirectory = join(root, ".tools");
const uvVersion = "0.12.3";
const uvExecutable = join(toolsDirectory, "uv", platform() === "win32" ? "uv.exe" : "uv");
const venvPython = platform() === "win32"
  ? join(root, ".venv", "Scripts", "python.exe")
  : join(root, ".venv", "bin", "python");
const runtimeDirectory = join(root, "runtime");
const activeWorker = join(runtimeDirectory, "local", "bin", platform() === "win32" ? "registration_worker.exe" : "registration_worker");
const localConfigPath = join(root, "config", "local.json");

async function readLocalConfig() {
  const config = JSON.parse(await readFile(localConfigPath, "utf8"));
  if (!Number.isInteger(config.port) || config.port < 1 || config.port > 65535) {
    throw new Error("config/local.json: port must be an integer between 1 and 65535");
  }
  if (!Number.isInteger(config.web_port) || config.web_port < 1 || config.web_port > 65535) {
    throw new Error("config/local.json: web_port must be an integer between 1 and 65535");
  }
  if (!Number.isInteger(config.source_retention_hours) || config.source_retention_hours < 1) {
    throw new Error("config/local.json: source_retention_hours must be a positive integer");
  }
  return config;
}

async function assertPortAvailable(port, serviceName) {
  await new Promise((resolveCheck, rejectCheck) => {
    const server = createServer();
    server.unref();
    server.once("error", (error) => {
      const reason = error.code === "EACCES"
        ? "the port is blocked or reserved by Windows"
        : error.code === "EADDRINUSE"
          ? "the port is already in use"
          : error.message;
      rejectCheck(new Error(`${serviceName} cannot bind to 127.0.0.1:${port}: ${reason}. Change the port in config/local.json.`));
    });
    server.listen({ host: "127.0.0.1", port, exclusive: true }, () => {
      server.close((error) => error ? rejectCheck(error) : resolveCheck());
    });
  });
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { cwd: root, stdio: "inherit", shell: false, ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} failed with exit code ${result.status}`);
}

function managedEnvironment() {
  return {
    ...process.env,
    UV_CACHE_DIR: join(toolsDirectory, "uv-cache"),
    UV_PYTHON_INSTALL_DIR: join(toolsDirectory, "python"),
    UV_PYTHON_BIN_DIR: join(toolsDirectory, "python-bin"),
    UV_NO_MODIFY_PATH: "1",
  };
}

function uvAsset() {
  const key = `${platform()}-${arch()}`;
  const assets = {
    "win32-x64": "uv-x86_64-pc-windows-msvc.zip",
    "linux-x64": "uv-x86_64-unknown-linux-gnu.tar.gz",
    "darwin-x64": "uv-x86_64-apple-darwin.tar.gz",
    "darwin-arm64": "uv-aarch64-apple-darwin.tar.gz",
  };
  const asset = assets[key];
  if (!asset) throw new Error(`Unsupported local runtime platform: ${key}`);
  return asset;
}

async function download(url, destination) {
  const response = await fetch(url, { redirect: "follow", signal: AbortSignal.timeout(300000) });
  if (!response.ok) throw new Error(`Download failed (${response.status}): ${url}`);
  if (!response.body) throw new Error(`Download returned an empty body: ${url}`);
  await pipeline(Readable.fromWeb(response.body), createWriteStream(destination));
}

async function fileSha256(path) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest("hex");
}

async function findFile(directory, filename) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) {
      const found = await findFile(path, filename);
      if (found) return found;
    } else if (entry.name === filename) {
      return path;
    }
  }
  return undefined;
}

async function ensureUv() {
  if (existsSync(uvExecutable)) return;
  const asset = uvAsset();
  const baseUrl = `https://github.com/astral-sh/uv/releases/download/${uvVersion}`;
  const temporary = join(toolsDirectory, "uv-download");
  await rm(temporary, { recursive: true, force: true });
  await mkdir(temporary, { recursive: true });
  const archive = join(temporary, asset);
  console.log(`[setup] Downloading uv ${uvVersion} for ${platform()}-${arch()}...`);
  await download(`${baseUrl}/${asset}`, archive);
  await download(`${baseUrl}/${asset}.sha256`, `${archive}.sha256`);
  const checksumText = await readFile(`${archive}.sha256`, "utf8");
  const expected = checksumText.trim().split(/\s+/)[0].toLowerCase();
  const actual = await fileSha256(archive);
  if (actual !== expected) throw new Error(`uv SHA-256 mismatch: expected ${expected}, got ${actual}`);
  const extracted = join(temporary, "extracted");
  await mkdir(extracted, { recursive: true });
  run("tar", ["-xf", archive, "-C", extracted]);
  const binary = await findFile(extracted, platform() === "win32" ? "uv.exe" : "uv");
  if (!binary) throw new Error("uv executable was not found in the verified archive");
  await mkdir(dirname(uvExecutable), { recursive: true });
  await copyFile(binary, uvExecutable);
  if (platform() !== "win32") run("chmod", ["755", uvExecutable]);
  await rm(temporary, { recursive: true, force: true });
}

async function nativeFiles(directory) {
  const files = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    if (entry.name === ".git") continue;
    const path = join(directory, entry.name);
    if (entry.isDirectory()) files.push(...await nativeFiles(path));
    else if (relative(root, path).replaceAll("\\", "/") !== "cpp/vendor/laszip/docs/Makefile") files.push(path);
  }
  return files;
}

async function nativeSourceHash() {
  const files = [join(root, "CMakeLists.txt"), join(root, "CMakePresets.json")];
  files.push(...await nativeFiles(join(root, "cpp")));
  files.push(...await nativeFiles(join(root, "libs", "cloudcompare_core")));
  files.sort((left, right) => left.localeCompare(right));
  const hash = createHash("sha256");
  for (const file of files) {
    hash.update(relative(root, file).replaceAll("\\", "/"));
    hash.update("\0");
    const bytes = await readFile(file);
    hash.update(/\.(?:png|las|laz|enc)$/i.test(file)
      ? bytes
      : Buffer.from(bytes.toString("latin1").replaceAll("\r\n", "\n"), "latin1"));
    hash.update("\0");
  }
  return hash.digest("hex");
}

function visualStudioAvailable() {
  if (process.env.REGISTRATION_NATIVE_MODE === "prebuilt") return false;
  if (platform() !== "win32") return false;
  const programFilesX86 = process.env["ProgramFiles(x86)"] || "C:\\Program Files (x86)";
  const vswhere = join(programFilesX86, "Microsoft Visual Studio", "Installer", "vswhere.exe");
  if (!existsSync(vswhere)) return false;
  const result = spawnSync(vswhere, ["-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"], { encoding: "utf8" });
  return result.status === 0 && result.stdout.trim().length > 0;
}

function prebuiltPaths() {
  if (platform() === "win32" && arch() === "x64") {
    const directory = join(root, "runtime-bin", "win32-x64");
    return { binary: join(directory, "registration_worker.exe"), manifest: join(directory, "manifest.json") };
  }
  throw new Error(`No prebuilt local worker for ${platform()}-${arch()}. Use Docker or install a native C++ toolchain.`);
}

async function writeNativeManifest(binary, manifest, sourceHash) {
  const bytes = await readFile(binary);
  const metadata = {
    schema_version: 1,
    platform: `${platform()}-${arch()}`,
    worker_sha256: createHash("sha256").update(bytes).digest("hex"),
    source_sha256: sourceHash,
    build: "Visual Studio 2022 Release, static MSVC runtime",
  };
  await writeFile(manifest, `${JSON.stringify(metadata, null, 2)}\n`, "utf8");
}

async function buildNative() {
  if (platform() !== "win32" || !visualStudioAvailable()) {
    throw new Error("Visual Studio 2022 C++ Build Tools were not found. Ordinary users can run pnpm run dev with the provided prebuilt worker.");
  }
  console.log("[native] Building registration_worker with Visual Studio 2022...");
  const cmake = spawnSync("cmake", ["--version"], { encoding: "utf8", windowsHide: true });
  if (cmake.error || cmake.status !== 0) {
    throw new Error("CMake is unavailable. Maintainers must install CMake 3.25+ and make cmake available on PATH before running pnpm run build:native. Deployment users should use the complete prebuilt delivery.");
  }
  run("cmake", ["--preset", "windows-release"]);
  run("cmake", ["--build", "--preset", "windows-release"]);
  const built = join(root, "build", "windows-release", "Release", "registration_worker.exe");
  if (!existsSync(built)) throw new Error(`Native build did not produce ${built}`);
  const target = prebuiltPaths();
  await mkdir(dirname(target.binary), { recursive: true });
  await copyFile(built, target.binary);
  for (const extraName of [
    "gaussian_merge_worker.exe",
    "gaussian_lod_worker.exe",
    "gaussian_sog_worker.exe",
  ]) {
    const extraBuilt = join(root, "build", "windows-release", "Release", extraName);
    if (existsSync(extraBuilt)) {
      await copyFile(extraBuilt, join(dirname(target.binary), extraName));
    }
  }
  await writeNativeManifest(target.binary, target.manifest, await nativeSourceHash());
  console.log(`[native] Updated ${relative(root, target.binary)} and manifest.json`);
}

async function ensureWorker() {
  const target = prebuiltPaths();
  if (!existsSync(target.binary) || !existsSync(target.manifest)) {
    throw new Error("Prebuilt delivery is incomplete: registration_worker.exe or manifest.json is missing. Update to a complete matching release. Maintainers: run pnpm run build:native and deliver the worker and manifest together.");
  }
  const manifest = JSON.parse(await readFile(target.manifest, "utf8"));
  const sourceHash = await nativeSourceHash();
  if (manifest.source_sha256 !== sourceHash) {
    throw new Error("Prebuilt delivery does not match the C++ source. Update to a complete matching release; deployment does not require CMake or Visual Studio. Maintainers: run pnpm run build:native, verify, and deliver the source, worker and manifest together.");
  }
  const workerBytes = await readFile(target.binary);
  const workerHash = createHash("sha256").update(workerBytes).digest("hex");
  if (workerHash !== manifest.worker_sha256) throw new Error("Prebuilt worker SHA-256 verification failed");
  await mkdir(dirname(activeWorker), { recursive: true });
  await copyFile(target.binary, activeWorker);
  console.log(`[setup] Active worker: ${relative(root, activeWorker)}`);
}

async function setup() {
  const config = await readLocalConfig();
  await ensureUv();
  const environment = managedEnvironment();
  run(uvExecutable, ["python", "install", "3.12"], { env: environment });
  run(uvExecutable, ["sync", "--python", "3.12", "--no-dev"], { env: environment });
  if (platform() === "win32" && arch() === "x64") run(venvPython, ["scripts/setup-copc.py"]);
  await ensureWorker();
  console.log("[setup] Local runtime is ready.");
}

async function openDevelopmentPage(url, shutdown) {
  const signal = AbortSignal.any([shutdown, AbortSignal.timeout(30000)]);
  try {
    while (true) {
      // Vite proxies /health to the API, so a successful check covers both servers.
      const ready = await fetch(new URL("/health", url), {
        headers: { Accept: "application/json" },
        signal: AbortSignal.any([signal, AbortSignal.timeout(1000)]),
      }).then(async (response) => response.ok && (await response.json()).status === "ok").catch(() => false);
      signal.throwIfAborted();
      if (ready) break;
      await delay(250, undefined, { signal });
    }
  } catch {
    if (!shutdown.aborted) console.warn(`[local] Browser launch skipped: services did not become ready. Open ${url} manually.`);
    return;
  }

  const [command, ...args] = platform() === "win32"
    ? ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Start-Process", url]
    : [platform() === "darwin" ? "open" : "xdg-open", url];
  const browser = spawn(command, args, { stdio: "ignore", windowsHide: true });
  const warn = () => console.warn(`[local] Could not open the default browser. Open ${url} manually.`);
  browser.once("error", warn);
  browser.once("exit", (code) => { if (code !== 0) warn(); });
}

async function serve(development) {
  await setup();
  const { port, web_port: webPort, source_retention_hours: sourceRetentionHours } = await readLocalConfig();
  await assertPortAvailable(port, "API");
  if (development) await assertPortAvailable(webPort, "Web development server");
  const environment = {
    ...process.env,
    REGISTRATION_RUNTIME_ROOT: runtimeDirectory,
    REGISTRATION_WORKER_PATH: activeWorker,
    REGISTRATION_MAX_CONCURRENT_JOBS: process.env.REGISTRATION_MAX_CONCURRENT_JOBS || "1",
    REGISTRATION_WORKER_TIMEOUT_SECONDS: process.env.REGISTRATION_WORKER_TIMEOUT_SECONDS || "1800",
    REGISTRATION_RESULT_RETENTION_HOURS: process.env.REGISTRATION_RESULT_RETENTION_HOURS || "168",
    REGISTRATION_CLEANUP_INTERVAL_SECONDS: process.env.REGISTRATION_CLEANUP_INTERVAL_SECONDS || "3600",
    REGISTRATION_SOURCE_RETENTION_HOURS: process.env.REGISTRATION_SOURCE_RETENTION_HOURS || String(sourceRetentionHours),
  };
  console.log(`[local] Starting API at http://localhost:${port}`);
  const api = spawn(venvPython, ["-m", "uvicorn", "app:app", "--app-dir", join(root, "service"), "--host", "127.0.0.1", "--port", String(port), "--log-config", join(root, "service", "logging.json")], {
    cwd: root,
    env: environment,
    stdio: "inherit",
  });
  const services = [{ name: "API", child: api }];
  if (development) {
    console.log(`[local] Starting web development server at http://localhost:${webPort}`);
    const web = spawn(process.execPath, [join(root, "node_modules", "vite", "bin", "vite.js"), "--config", "web/vite.config.ts", "--strictPort"], {
      cwd: root,
      env: environment,
      stdio: "inherit",
      shell: false,
    });
    services.push({ name: "Web development server", child: web });
  }
  const shutdown = new AbortController();
  let stopping = false;
  let requestedStop = false;
  let forceStopTimer = null;

  const isRunning = ({ child }) => child.exitCode === null && child.signalCode === null;
  const killService = ({ child }, signal, force = false) => {
    if (child.exitCode !== null || child.signalCode !== null) return;
    if (platform() === "win32") {
      if (!force && signal === "SIGINT") return;
      if (child.pid) {
        spawnSync("taskkill", ["/pid", String(child.pid), "/t", "/f"], { stdio: "ignore", windowsHide: true });
      } else {
        try { child.kill(); } catch {}
      }
      return;
    }
    try {
      if (force) child.kill("SIGKILL");
      else if (!child.killed) child.kill(signal);
    } catch {}
  };

  const stopAll = (signal, reason) => {
    shutdown.abort();
    const running = services.filter(isRunning);
    if (stopping) {
      if (running.length > 0) {
        console.log(`[local] Force stopping remaining services (${running.map((item) => item.name).join(", ")})...`);
        running.forEach((item) => killService(item, signal, true));
      }
      return;
    }
    stopping = true;
    if (running.length > 0) {
      console.log(`\n[local] ${reason}, stopping ${running.map((item) => item.name).join(" and ")}...`);
      running.forEach((item) => killService(item, signal, false));
      const escalateMs = platform() === "win32" && signal === "SIGINT" ? 1500 : 5000;
      forceStopTimer = setTimeout(() => {
        const stragglers = services.filter(isRunning);
        if (stragglers.length > 0) {
          console.log(`[local] Force stopping remaining services (${stragglers.map((item) => item.name).join(", ")})...`);
          stragglers.forEach((item) => killService(item, "SIGKILL", true));
        }
      }, escalateMs);
      forceStopTimer.unref();
    }
  };

  const handleSignal = (signal) => {
    requestedStop = true;
    stopAll(signal, `Received ${signal}`);
  };
  for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, handleSignal);
  if (development) void openDevelopmentPage(`http://127.0.0.1:${webPort}/`, shutdown.signal);

  let firstUnexpectedCode = null;
  const exitPromises = services.map((service) => new Promise((resolveExit) => {
    if (!isRunning(service)) {
      resolveExit();
      return;
    }
    service.child.once("exit", (code, signal) => {
      if (!stopping) {
        firstUnexpectedCode = code ?? 1;
        stopAll("SIGTERM", `${service.name} exited unexpectedly (${signal ? `signal ${signal}` : `code ${code ?? 1}`})`);
      }
      resolveExit();
    });
  }));

  await Promise.all(exitPromises);
  if (forceStopTimer) clearTimeout(forceStopTimer);
  for (const signal of ["SIGINT", "SIGTERM"]) process.off(signal, handleSignal);
  console.log("[local] All services stopped.");
  process.exitCode = requestedStop ? 0 : (firstUnexpectedCode ?? 0);
}

async function test() {
  await setup();
  if (visualStudioAvailable()) {
    run("ctest", ["--preset", "windows-release", "--output-on-failure"]);
  } else {
    run(activeWorker, ["inspect-pcd", join(root, "source", "pcd", "GlobalMap.pcd")]);
  }
}

function testService() {
  if (!existsSync(venvPython)) throw new Error("Local Python environment is missing. Run pnpm install first.");
  run(venvPython, ["-m", "unittest", "discover", "-s", "tests/service", "-p", "test_*.py"]);
}

const command = process.argv[2];
if (command === "setup") await setup();
else if (command === "dev") await serve(true);
else if (command === "start") await serve(false);
else if (command === "build-native") { await buildNative(); await ensureWorker(); }
else if (command === "test") await test();
else if (command === "test-service") testService();
else throw new Error(`Unknown local runtime command: ${command}`);
