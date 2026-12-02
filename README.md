# 高斯视界

高斯编辑的操作顺序、工作层与正式处理的区别、历史恢复及当前验收边界，见 [高斯编辑操作流程](docs/GAUSSIAN_EDITOR_WORKFLOW_REVIEW.md)。

高斯编辑工具栏的「加载 KMZ／KML」可多选本地参考文件，点名称、图标和航线沿用高斯浏览的显示方式。参考图层仅在当前编辑会话显示。模型缺少定位信息时，先在「坐标」中补全并保存投影 EPSG 和参考点。

当前可开始高斯编辑用户功能验证，按 [功能验证清单](docs/GAUSSIAN_EDITOR_USER_VALIDATION.md) 逐项操作并记录结果。

高斯视界提供高斯数据处理工具：首页进入「视界转换」「高斯流式数据处理」和「高斯合并」。「视界转换」支持两个具有点云性质的数据世界，通过粗配准→ICP 精配准建立矩阵转换关系，获取双向矩阵或同一位置的对应坐标；流式工具导入单个 Gaussian、完整数据集或用户确认顺序的 LOD 文件组，预览后生成并下载 Streamed SOG。高斯合并将多个 Gaussian PLY 的对应 LOD 层对齐、区域裁剪并逐层合并，可选生成新的 Streamed SOG。

流式工作台采用左侧任务流程与中央三维视口，历史任务、单模型剖切和坐标查询面板覆盖场景，不挤压视口。左侧地理定位支持 X／Y／Z 旋转快捷角度和北向俯视；定位参考点默认模型原点，也可选其他已知场景点，输入投影 EPSG 与东／北／高度，或 WGS84 经纬度与高度。原始 PLY 的 EPSG、offset 可预读；缺失时手动填写。原始文件地理轴向默认 X＝东、Y＝北、Z＝上、单位米，可在高级设置修改，观察旋转后场景方向自动换算。确认定位后选点或移动查询点，自动显示场景 XYZ、WGS84 经纬度及高度；内部反算原始模型位置并恢复投影坐标，观察旋转不改变同一模型点的真实位置。高度默认其域原始 RTK 椭球高，可手动切换，不执行高程基准转换；设置仅保存在本机当前任务，不改变原始数据或流式成果。CGCS2000 经纬度输出暂不提供。

通用接口将业务输出方向和 ICP 角色分开：

```text
业务方向：A→B 或 B→A
ICP 角色：移动 A／固定 B，移动 B／固定 A，或自动推荐
固定输出：T_a_to_b 与 T_b_to_a
```

当前已支持：

- Windows x64 一键本地安装和浏览器使用，普通用户不需要 Visual Studio 或 Python。
- Visual Studio 2022 原生算法开发和自动 Worker 替换。
- C++ 无界面点云配准 Worker。
- 网页上传单文件、数据集 ZIP 或完整数据集目录并查看结果。
- 独立的单模型三维预览、业务矩阵、坐标查询、坐标轴剖切及 Streamed SOG 生成和下载。
- Java、Python 等模块通过 HTTP API 调用。
- Docker Desktop 本地测试。
- Linux Docker 服务器部署。

HTTP API 与网页上传的最小可用版本已经完成。完整设计见 [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) 。真实进度见 [ROADMAP.md](ROADMAP.md) 。

正式接口说明见 [docs/API.md](docs/API.md) 。

本地运行和原生 Worker 管理见 [docs/LOCAL_DEVELOPMENT.md](docs/LOCAL_DEVELOPMENT.md) 。

## Windows 本地一键运行

高斯浏览支持在 LAS 模型属性中点击「转换为 COPC」。在本机文件选择器中确认已打开的 LAS 后，后台会在源目录生成同名 `.copc.laz`，视口自动切换原图层。已有同名文件会先校验，转换期间可继续浏览。直接加载 COPC 时，属性面板显示 COPC 格式。

Windows x64 的常规安装流程会按 `scripts/copc-win64.lock` 下载并校验独立 PDAL 运行时。首次安装需要联网，随后转换可离线运行。需要指定本机已有的 PDAL 时，在 `config/local.json` 添加 `copc_pdal_path`，值为支持 `writers.copc` 的可执行文件绝对路径，然后运行 `pnpm run setup:local`。

上传时模型 A／B 可分别配置文件坐标→业务坐标的平移、旋转和缩放，留空默认为单位变换；矩阵由页面自动生成。工作台模型区可再次修改，修改后需要重新粗配准和 ICP。最终 `a_to_b`／`b_to_a` 是业务坐标矩阵，原始文件矩阵保留为技术诊断字段。

配准视图使用业务局部坐标；粗配准数值和 ICP 初值表示移动模型业务局部坐标→固定模型业务局部坐标。服务先应用各模型业务预变换，再进行刚体 ICP；非等比缩放通过分层显示保留，原始文件不变。坐标查询的「原始位置」显示各模型自己的业务预变换。刷新或从历史继续任务时，仅恢复与当前预变换一致的最近成功结果。

通用工作台完成 ICP 后，点击「坐标查询」可在模型 A 或 B 上拾取预览点，或直接输入业务 XYZ；另一模型的业务坐标按最终双向矩阵实时计算。红色点对应 A，蓝色线框球对应 B，可用平移手柄调整。通过「配准位置／原始位置」切换查看同一坐标对，面板坐标不随显示变化。点击「返回配准编辑」恢复配准姿态；重新粗调、修改预变换或切换移动角色后，需要重新 ICP 才能查询。

工具栏的「A 原点／轴」「B 原点／轴」分别显示应用预变换后的文件零点与 XYZ 方向。LAS／LAZ 显示使用局部偏移，坐标面板还原业务坐标；取点来自轻量中心点预览，不保证命中 Gaussian 椭球视觉表面。第一版查询点仅保存在当前页面，可复制坐标对及 ICP 任务 ID 留存。

```powershell
pnpm install
pnpm run dev
```

开发模式下，前端和 API 就绪后会用系统默认浏览器打开工具箱首页，默认地址为 `http://127.0.0.1:5273/`。如果自动打开失败，可复制终端提示中的地址手动访问。API 默认运行在 `http://127.0.0.1:8865`，OpenAPI 文档可从 `http://127.0.0.1:5273/docs` 打开。模型 A、模型 B 均可选择 `.ply`、`.pcd`、`.las`、`.laz`、`.sog`、数据集 ZIP 或包含 `meta.json`／`lod-meta.json`／`.lcc`／`.lcc2` 入口的完整目录。上传结构和版本白名单见 [数据格式兼容规范](docs/DATA_FORMAT_COMPATIBILITY.md) ，真实样本与跨平台结果见 [阶段 13 验收记录](docs/STAGE13_ACCEPTANCE.md) 。

首页的流式处理入口位于 `/streaming`。单文件使用 PLY／SPZ／SOG，目录数据集应选择完整目录或 ZIP；Chrome／Edge 的目录按钮直接选择当前目录，其他浏览器使用目录文件输入回退。已有 LOD 文件组首版接收两份及以上 Gaussian PLY，页面按自然编号预排，LOD 0 表示最精细层，提交前可调整顺序。业务矩阵和剖切只影响预览，不写入输出。任务完成后可在中心点、原始 Gaussian 和生成缓存之间切换，并流式保存 ZIP；下载失败后可从头重试，继续使用已选择的保存位置。

流式任务的源文件、计算文件和预览也使用 `source_retention_hours`。页面可延长保留或主动释放；到期清理保留已生成的 Streamed SOG 输出，并跳过正在准备、生成或下载的任务。

如需修改端口或 v2 会话源文件保留时间，编辑 `config/local.json` 中的 `port`（API）、`web_port`（开发页面）和 `source_retention_hours` 后重新启动服务，无需设置系统或终端环境变量。

API 鉴权默认关闭。生产部署可设置 `REGISTRATION_AUTH_ENABLED=true`，并通过 `REGISTRATION_API_KEY_HASHES` 配置逗号分隔的 `key_id:user|admin:sha256` 记录；配置中只保存原始 Key 的 SHA-256 十六进制摘要。客户端在 `X-API-Key` 请求头传入原始 Key，网页可在首页顶部输入，Key 仅保存在当前浏览器会话。普通用户只能访问自己创建的会话、任务和历史，管理员可访问全部资源；启用鉴权前生成的无归属记录仅管理员可读。

工作台采用顶部应用栏、左侧模型与业务矩阵、中央三维视口、右侧工具与配准检查器、底部结果区。剖切、原点平面和坐标查询停靠右侧；窄屏按纵向排列，参数和执行操作仍可访问。当前选定的移动模型可平移和旋转，粗配准不提供缩放，文件格式不决定模型角色。默认加载轻量中心点；包含完整 Gaussian 属性的模型可按需加载 Gaussian，Streamed SOG 及由 LCC／LCC2 转换的数据保留流式 LOD，切回中心点时卸载显示资源。

`pnpm install` 自动管理项目内 Python 3.12、锁定的 Python 包和预编译 C++ Worker。部署始终校验并使用仓库提供的 Worker，不自动调用 Visual Studio 或 CMake。交付文件缺失或与源码不匹配时，请更新完整的匹配版本。维护者修改原生源码后，须在 VS 2022 C++ 与 CMake 3.25+ 环境执行 `pnpm run build:native`，验证后将源码、`runtime-bin/win32-x64/registration_worker.exe` 与 `manifest.json` 一起提交。

结果区分别展示业务场景转换矩阵和原始模型坐标转换矩阵，并标明 A→B／B→A 方向。业务使用 `a_to_b` 或 `b_to_a`；原始文件坐标换算使用 `file_a_to_b` 或 `file_b_to_a`，两套矩阵均支持复制。

LAS／LAZ 坐标由 LASzip 以双精度应用 scale／offset；各模型记录双精度原点，ICP 在局部坐标中运行，最终双向矩阵恢复原点与业务预变换。项目不执行 CRS 重投影，两个模型必须表达同一物理空间和长度单位。

工作台默认参数为 `min_rms_decrease=0.00001`、`sampling_limit=50000`、`overlap=1.0`、`random_seed=42`，可在 ICP 参数区修改。固定种子用于可复现回归；RMS 和重复性不能单独证明绝对坐标精度。ICP 读取会话保存的原始模型并应用业务预变换，浏览器轻量预览、Gaussian 显隐及剖切不参与计算。

同一会话支持多轮配准。每轮完成后恢复粗配准和参数编辑；下一轮以当前移动模型的业务局部→固定模型业务局部矩阵为初值。再次粗调、应用业务矩阵或切换移动角色后，旧结果停止显示且坐标查询失效，需要重新执行 ICP。

“在三维场景中显示配准过程”默认关闭，但在 ICP 运行期间始终可操作。中途勾选时，页面通过 SSE 直接读取当前最新一轮并继续更新移动模型；取消勾选只停止视口动画，不会终止 ICP，再次勾选会接回当前进度。实时姿态只用于观察收敛过程；成功时由最终结果矩阵覆盖，终止时停留的未收敛姿态不得用于航点转换。

逐轮迭代、RMS、点数和耗时显示在三维视口工具栏下方。当前移动／固定模型及黄色／灰色说明显示在左侧第 1 步“模型”区域。若移动模型的包围盒对角线达到固定模型的 `1.25` 倍，页面会提示“大范围移动匹配小范围”的错误收敛风险，并建议交换 ICP 移动／固定角色；业务矩阵方向无需随之改变，直接读取服务返回的目标方向矩阵即可。

三维视口工具栏的模型显隐组提供「A：显示」和「B：显示」开关，可独立隐藏或恢复两个模型。显示状态只影响浏览器视口，不影响粗配准矩阵、ICP 输入或最终结果；隐藏当前移动模型时，其变换手柄也会同步隐藏。显示开关在 ICP 运行期间仍可操作。

v2 通用会话的原始模型和预览默认保留 24 小时，以便继续粗配准或重新执行 ICP；首页历史区可延长 24 小时或立即释放。释放后只保留轻量结果档案，包括双向矩阵、模型摘要与 SHA-256、ICP 参数、RMS、版本和时间。服务每 3600 秒执行一次到期清理。可在 `docker/docker-compose.yml` 中调整：

```text
REGISTRATION_RESULT_RETENTION_HOURS
REGISTRATION_CLEANUP_INTERVAL_SECONDS
REGISTRATION_SOURCE_RETENTION_HOURS
```

清理范围仅限服务管理的 `runtime/jobs/{job_id}` 和 `runtime/manual-sessions/{session_id}`，不会处理只读的 `source` 原始数据。历史档案保存在 `runtime/history/{workspace_id}`，源文件释放后矩阵仍可查看和复制。

仅提供通用 `v2` 会话及任务接口，旧版 `v1` API 与手工配准页面已移除：

```text
POST /api/v2/registration-sessions
GET  /api/v2/registration-sessions/{session_id}
POST /api/v2/registration-sessions/{session_id}/register
GET  /api/v2/registration-history?workspace_id={workspace_id}
POST /api/v2/registration-sessions/{session_id}/retain
POST /api/v2/registration-sessions/{session_id}/release
POST /api/v2/registration-sessions/{session_id}/resume
POST /api/v2/registrations/{job_id}/cancel
GET  /api/v2/registrations/{job_id}
GET  /api/v2/registrations/{job_id}/result
GET  /api/v2/registrations/{job_id}/events
GET  /api/v2/registrations/{job_id}/files/{filename}
GET  /health
```

独立流式任务接口：

```text
POST /api/v2/streaming-tasks
GET  /api/v2/streaming-tasks?workspace_id={workspace_id}
GET  /api/v2/streaming-tasks/{task_id}
PUT  /api/v2/streaming-tasks/{task_id}/business-transform
POST /api/v2/streaming-tasks/{task_id}/generate
POST /api/v2/streaming-tasks/{task_id}/retain
POST /api/v2/streaming-tasks/{task_id}/release
GET  /api/v2/streaming-tasks/{task_id}/preview
GET  /api/v2/streaming-tasks/{task_id}/download
```

高斯合并从首页「高斯合并」进入。每个模型选择至少一份 Gaussian PLY，选择后仅读取本地文件头，以表格显示各 LOD 的来源、EPSG、offset、格式和点数；地理信息可手动填写，原点按源投影坐标显示，未知时全部留空。按精细到粗略确认 LOD 对应关系，最粗层 PLY 用于初始点云预览；新建任务不上传已有流式数据。模型具有相同投影 EPSG 和完整 offset 时，以目标模型原点自动对齐；若投影 EPSG 不同，导入卡片会显示目标投影原点。核对源文件单位和上方向，点击「确认自动转换到目标坐标系」后创建任务；系统保留上传文件，将各 LOD 的高斯中心逐点转换至目标投影，按当地投影方向旋转高斯，保留物理尺寸和高度。预览、裁剪和合并使用转换副本，需为副本预留磁盘空间。当前支持米制投影之间的水平转换。点击待合入模型卡片后可用平移／旋转手柄或数值位移继续校正。目标模型固定为场景原点，其卡片可切换编辑投影 XYZ 与 WGS84 经纬度；修改输出地理锚点不改变模型相对位置和边界。场景默认锁定俯视正交，仅可平移缩放；切换三维透视后可旋转。每个模型可独立显隐；绘制边界支持捕捉其他边界顶点及边线、插入和删除顶点，并可对当前边界顶点编辑撤销恢复。边界贯穿全部高度并作用于每个对应 LOD。合并任务区可选择一个或多个 LOD，显示逐层状态和进度；完成后可预览及下载 PLY ZIP。流式生成由用户另行触发，服务端先校验合并层级连续、文件有效及层级属性一致，再生成并允许下载流式 ZIP。文件 XYZ 按各模型单位与比例换算，投影 offset 以米计；高度基准需要核对。合并任务保存在 `runtime/gaussian-merge-tasks`，当前不自动删除上传源和成果；大场景导入前应预留输入副本与合并输出的磁盘空间。

任务页右侧场景左上工具条可选择原始 Gaussian 或点云，并切换已上传的 LOD；初始使用最粗层点云。点击「绘制边界」后逐点绘制，点击起点或按 Enter 闭合；「边界管理」可重新选中边界、拖动顶点或删除。每条边界分别为每个模型选择「不处理」「删除边界内」或「删除边界外」；多条边界的删减条件共同作用于各层 LOD。

高斯合并任务接口：

```text
POST /api/v2/gaussian-merges
GET  /api/v2/gaussian-merges/coordinate-preview?epsg={epsg}&x={x}&y={y}&z={z}
GET  /api/v2/gaussian-merges?workspace={workspace_id}
GET  /api/v2/gaussian-merges/{task_id}
PUT  /api/v2/gaussian-merges/{task_id}/regions
GET  /api/v2/gaussian-merges/{task_id}/preview
GET  /api/v2/gaussian-merges/{task_id}/preview?level={level}
GET  /api/v2/gaussian-merges/{task_id}/lod/{level}/{model}
POST /api/v2/gaussian-merges/{task_id}/merge
GET  /api/v2/gaussian-merges/{task_id}/preview-merged/{level}
GET  /api/v2/gaussian-merges/{task_id}/download/ply
POST /api/v2/gaussian-merges/{task_id}/generate
GET  /api/v2/gaussian-merges/{task_id}/download/streamed
```

调用顺序：上传模型创建会话，等待会话就绪，提交配准，再通过响应中的状态和结果链接读取任务。已有历史矩阵档案保留，旧任务链接在读取时转换为 v2。

## Docker 部署与验证

Docker Desktop 使用 WSL2 Linux 后端。`ubuntu:24.04` 是容器基础镜像，不会安装或替换本机 WSL 发行版。

使用 pnpm 构建并启动镜像：

```powershell
pnpm run docker:build
pnpm run docker:up
```

Docker 与本地服务默认都使用 `8865` 端口，切换前先停止另一种运行方式。

Docker 构建继续使用官方 npm 源。依赖安装先使用 Node 默认 TLS；失败后自动限定 TLS 1.2 重试一次，仍失败则终止构建。重试保留锁定版本、冻结锁文件、证书及完整性校验，仅作用于依赖下载命令，不改变运行容器的 TLS 设置。APT 下载与安装也采用有限重试，无需调整本机 VPN 或代理。

检查默认 PCD：

```powershell
docker compose -f docker\docker-compose.yml run --rm registration-worker
```

使用 `source/ply/point_cloud.ply` 和 `source/pcd/GlobalMap.pcd` 执行真实配准：

```powershell
docker compose -f docker\docker-compose.yml run --rm registration-worker register `
  --ply /data/source/ply/point_cloud.ply `
  --pcd /data/source/pcd/GlobalMap.pcd `
  --output-dir /data/runtime/jobs/docker-real `
  --random-seed 42
```

结果写入 `runtime/jobs/docker-real/`。其中 `ply_to_pcd_matrix.txt` 是业务需要的 PLY→PCD 矩阵，`registration.json` 包含双向矩阵、RMS、点数、参数和耗时。
