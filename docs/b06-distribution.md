# GISMap 0.9.0 本地安装与回退指南（B06）

> 0.9.0 是本地候选，回退基线为 0.8.2。未上传 PyPI，整版尚未签收。参阅[本次实测](acceptance/0.9.0-b06.md)和[验收标准](acceptance-criteria.md)中的 G06 与 B06。

## 从离线包快速复验

解压后在包根目录运行以下命令。请使用 CPython 3.12，按本机情况设置 QGIS 根目录。脚本校验离线包，再从本地依赖目录安装 uv，使用全新缓存和本地 wheel 启动 MCP。输出目录必须尚不存在。

```powershell
python scripts/b06_offline.py . --check
if ($LASTEXITCODE) { throw "Bundle check failed" }
python scripts/b06_offline.py . --out ../b06-win-check --qgis "D:/Program Files/QGIS"
```

独立 Linux 复验使用 [B05 镜像](../examples/090/isolated/Dockerfile)和 `python:3.12-slim`。先在联网准备阶段构建或拉取这两个镜像。以下命令在解压目录的 PowerShell 中执行。容器仅读取包目录，独立写入新建的结果目录。Linux 运行依赖来自 `linux-wheels/`，QGIS 3.40.6 从镜像提供。无 QGIS 场景只验证工具清单和诊断。

```powershell
$root = (Get-Location).Path
$out = (New-Item -ItemType Directory ../b06-linux-check -ErrorAction Stop).FullName
$opts = @("run", "--rm", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "1000:1000", "-e", "HOME=/tmp", "-v", "${root}:/bundle:ro", "-v", "${out}:/results")
docker @opts gismap-b05:local python /bundle/scripts/b06_offline.py /bundle --out /results/with-qgis --qgis /usr
if ($LASTEXITCODE) { throw "QGIS probe failed" }
docker @opts python:3.12-slim python /bundle/scripts/b06_offline.py /bundle --out /results/no-qgis --missing
```

查看各自的 `report.json` 和 `uvx.stderr`。更换依赖时请在新的暂存目录中重新构建，用 `python scripts/b06_offline.py <新目录> --seal` 生成一次锁定清单，再重新验收。不要为解决校验失败覆盖旧清单。

## 1. 范围与包根布局

以下手动安装和五阶段演练使用 Windows x64、CPython 3.12、QGIS 3.44.15 无头模式，MCP 工具总数为 17。本机演练包根为 `output_demo/090/b06/bundle/`，不随仓库分发。

| 路径 | 内容 |
| --- | --- |
| `dist/` | 0.9.0 候选：`gismap_mcp-0.9.0-py3-none-any.whl`、`gismap-mcp-0.9.0.tar.gz`、`gismap-client-plugin-0.9.0.zip`、`manifest.json`、`SHA256SUMS` |
| `previous/` | 0.8.2 旧版：至少保留 `gismap_mcp-0.8.2-py3-none-any.whl`；本机包同时保留旧 sdist、客户端 ZIP、`manifest.json`、`SHA256SUMS` |
| `wheels/` | Windows x64 / CPython 3.12 离线依赖（运行依赖、sdist 构建依赖与 uv 轮子）；若另有 `linux-wheels/`，不用于本节 Windows 流程 |

客户端 ZIP 只是 AI 客户端插件归档，不含 Python 运行时或 QGIS；归档静态检查不等于真实插件加载。不要把 GISMap 安装到 QGIS 自带 Python，也不要在 MCP 虚拟环境中安装 qgis/GDAL。

## 2. 安装前核对版本与 SHA-256

在仓库根目录打开 PowerShell，先核对版本、文件名与哈希；以下命令只读，不安装。`<包根>` 换成实际路径：

```powershell
$bundle = (Resolve-Path "output_demo/090/b06/bundle").Path   # 换成实际包根
$new = "0.9.0"
$old = "0.8.2"
$dist = Join-Path $bundle "dist"
$prev = Join-Path $bundle "previous"

$required = @(
    (Join-Path $dist "gismap_mcp-$new-py3-none-any.whl"),
    (Join-Path $dist "gismap-mcp-$new.tar.gz"),
    (Join-Path $dist "gismap-client-plugin-$new.zip"),
    (Join-Path $prev "gismap_mcp-$old-py3-none-any.whl")
)
foreach ($path in $required) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "缺少文件：$path" }
}

foreach ($folder in @($dist, $prev)) {
    Get-Content (Join-Path $folder "SHA256SUMS") | ForEach-Object {
        if ($_ -notmatch '^([0-9a-f]{64})\s+(\S+)$') { throw "无法解析校验行：$_" }
        $expected = $Matches[1]
        $name = $Matches[2]
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $folder $name)).Hash.ToLowerInvariant()
        if ($actual -ne $expected) { throw "SHA-256 不一致：$folder\$name" }
        Write-Host "OK $name $actual"
    }
}

$distVersions = (Get-Content (Join-Path $dist "manifest.json") -Raw | ConvertFrom-Json).versions
$prevVersions = (Get-Content (Join-Path $prev "manifest.json") -Raw | ConvertFrom-Json).versions
if ($distVersions.gismap_mcp -ne $new -or $distVersions.client_plugin -ne $new) { throw "dist 版本不是 $new" }
if ($prevVersions.gismap_mcp -ne $old -or $prevVersions.client_plugin -ne $old) { throw "previous 版本不是 $old" }
Write-Host "版本：dist=$($distVersions.gismap_mcp)，previous=$($prevVersions.gismap_mcp)"
```

- 候选版本必须高于前版（0.9.0 > 0.8.2），并与 `pyproject.toml`、`src/gismap_mcp/__init__.py`、`plugin/plugin.json` 一致；客户端 ZIP 版本须与 Python 包一致。`scripts/phase125_release.py` 构建时会校验这些字段，`scripts/phase125_install.py` 安装前会再次校验版本、`manifest.json` 与 `SHA256SUMS`。
- 同版本修订包不能只靠版本号区分，必须按 SHA-256 和独立目录识别；不要把[历史安装记录](phase125-install.md)中 0.8.1 的哈希当作 0.9.0 的哈希。复验时把上述命令输出的实际版本与 SHA-256 写入第 9 节记录表；本指南不预填哈希，重新构建后以新产物及其清单为准。

## 3. 在新建 venv 中离线安装

每个安装来源使用一个新建的空 venv，放在仓库外、含中文和空格的路径，避免仓库路径进入 `sys.path`；不要复用项目 `.venv` 作为运行环境，也不要使用 QGIS 自带 Python。以下从仓库根目录继续，沿用上节 `$bundle`、`$dist`、`$new`：

```powershell
# 取仓库 .venv 的基础解释器（应为 CPython 3.12）；也可改为本机 3.12 的 python.exe 路径
$py312 = & ".venv\Scripts\python.exe" -c "import sys; print(sys._base_executable)"
& $py312 --version

$work = Join-Path $env:TEMP ("GISMap 安装 验收 " + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $work | Out-Null
Set-Location $work

$env:PIP_NO_INDEX = "1"
$env:PIP_FIND_LINKS = Join-Path $bundle "wheels"
$env:PIP_NO_CACHE_DIR = "1"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:GISMAP_BACKEND = "headless"
$env:GISMAP_QGIS_ROOT = "D:\Program Files\QGIS"   # 按实际 QGIS 根目录修改

& $py312 -m venv "$work\venv-wheel"
& "$work\venv-wheel\Scripts\python.exe" -m pip install --no-index --find-links "$bundle\wheels" "$bundle\dist\gismap_mcp-$new-py3-none-any.whl"
& "$work\venv-wheel\Scripts\python.exe" -m pip check
& "$work\venv-wheel\Scripts\python.exe" -c "import importlib.metadata as m, pathlib, sys, gismap_mcp; assert m.version('gismap-mcp') == gismap_mcp.__version__ == '$new'; assert pathlib.Path(gismap_mcp.__file__).resolve().is_relative_to(pathlib.Path(sys.prefix) / 'Lib' / 'site-packages'); print(m.version('gismap-mcp'), gismap_mcp.__file__)"
```

sdist 首装另建 `venv-sdist`，同样执行 `pip install --no-index --find-links "$bundle\wheels" "$bundle\dist\gismap-mcp-$new.tar.gz"`，再用该 venv 的 `python.exe` 执行 `pip check` 和同样的版本、路径断言。`wheels/` 已包含 sdist 构建隔离所需的 setuptools、wheel 等依赖；不要省略 `--no-index --find-links`，不要加 `--no-deps`，不要临时联网补装依赖。安装后从仓库外的 `$work` 确认版本为 0.9.0、`gismap_mcp.__file__` 位于该 venv 的 `Lib\site-packages`，不能只看 `pip show`。

启动与客户端配置：让 MCP 客户端指向 `<venv>\Scripts\gismap-mcp.exe`，保留 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`、`GISMAP_BACKEND=headless`，重启后确认工具列表恰好 17 个且首个为 `check_qgis_environment`。各客户端配置位置见[客户端接入](client-setup.md)，本文不重复复制模板。

## 4. 使用 uvx 启动本地 wheel（干净、离线）

`uvx` 从本地 wheel 建立临时隔离环境，依赖仍全部来自 `wheels/`；须在断网状态下复验。`wheels/` 内含 `uv-0.12.19-py3-none-win_amd64.whl`，机器上没有 uvx 时可先用独立 venv 仅从离线目录安装 uv，再调用其中的 `uvx.exe`。在仓库根目录继续，沿用 `$py312`、`$bundle` 与 `$new`：

```powershell
$env:UV_OFFLINE = "1"
$env:UV_NO_CACHE = "1"
$env:UV_PYTHON_DOWNLOADS = "never"
$env:GISMAP_BACKEND = "headless"
$env:GISMAP_QGIS_ROOT = "D:\Program Files\QGIS"
uvx --isolated --offline --no-index --no-cache --find-links "$bundle\wheels" --python "$py312" --from "$bundle\dist\gismap_mcp-$new-py3-none-any.whl" gismap-mcp
```

- 若本机没有 `uvx`：先执行 `& $py312 -m venv "$work\venv-uv"`，再用 `& "$work\venv-uv\Scripts\python.exe" -m pip install --no-index --find-links "$bundle\wheels" uv` 离线安装，最后用 `& "$work\venv-uv\Scripts\uvx.exe"` 加相同参数。
- 该命令启动 stdio MCP server，正常不应向 stdout 打印日志；把它作为 MCP 客户端的 `command`/`args`（或填 `uvx.exe` 完整路径），并保留相同的 `UV_*`、`GISMAP_*` 环境变量。重启客户端后核对 17 个工具，再调用一次真实 `buffer_layer`（500 米）。
- 归档工具名清单、`check_qgis_environment` 返回、缓冲输出与日志，作为 B06 证据；仅看到进程启动不算通过。

## 5. 五阶段安装与回退复验（G06）

[scripts/phase125_install.py](../scripts/phase125_install.py) 自动执行五阶段：0.9.0 wheel 首装、0.9.0 sdist 首装，以及同一 transition 环境中 0.8.2 基线 → 0.9.0 升级 → 0.8.2 回退。回到仓库根目录后执行（`$work` 不再是当前目录）：

```powershell
# 在仓库根目录执行；以下路径按实际替换
$bundle = (Resolve-Path "output_demo/090/b06/bundle").Path
$sample = "<样本根目录>"           # 需含 processed/vectors/czt_cities_proj.gpkg
$project = "<用户 .qgz 工程路径>"  # 仅读取并复制到临时目录；可省略，但省略后不校验工程保留
$evidence = "output_demo/090/b06/g06"

& ".venv\Scripts\python.exe" scripts/phase125_install.py `
  --release "$bundle\dist" `
  --previous "$bundle\previous" `
  --wheels "$bundle\wheels" `
  --source "$sample" `
  --out "$evidence" `
  --qgis "D:\Program Files\QGIS" `
  --project "$project"
```

- 脚本要求 Windows、QGIS 3.44.15，且 `--out` 不在 `--source` 之下；它创建带中文和空格、位于仓库外的临时工作目录与三个新 venv，清空继承的 `PYTHON*`、`GISMAP_*`、`PIP_*`、`VIRTUAL_ENV` 并过滤 `PATH` 中的仓库路径，设置 `PIP_NO_INDEX`、`PIP_FIND_LINKS` 并禁用 pip 缓存。
- 每阶段检查 `pip check`、安装元数据与版本、`server.py` 所在目录和 `sys.path`，再启动该 venv 的 `Scripts\gismap-mcp.exe`：初始化、工具清单恰好 17 个、QGIS 3.44.15、500 米缓冲得到 3 个 `POLYGON`（EPSG:4526）；五阶段几何摘要必须一致，输入副本哈希和受保护文件（`layout_presets.json` 与 `--project` 复制的工程）哈希必须不变，`dist/` 与 `previous/` 的校验清单前后不变。
- 脚本会打印本次证据目录，其中 `report.json`、`install.log`、各阶段 `-1` 至 `-4` JSON、stderr 与 `.gpkg` 均需归档。`--project` 省略时只校验 `layout_presets.json`；若需工程保留证据必须提供。该脚本不覆盖 uvx 启动和缺少 QGIS 提示，这两项按第 4、6 节另行留证。

## 6. 缺少本地 QGIS 时的提示与路径配置

未安装 QGIS 或路径不可用时，MCP server 仍可启动并列出 17 个工具，但 `check_qgis_environment` 返回 `ok: false`，`error.code` 为 `QGIS_ENVIRONMENT_ERROR`，`error.details.code` 为 `QGIS_NOT_FOUND`，`error.details.hints` 提示：

1. 安装 QGIS Desktop LTR 3.28+（`https://qgis.org/download/`）后重启 MCP server；
2. 把 `GISMAP_QGIS_ROOT` 指向包含 `apps\qgis-ltr` 的目录（例如 `D:\Program Files\QGIS`），并确认 `<root>\bin\python-qgis-ltr.bat` 存在；
3. PyQGIS Worker 必须运行在 QGIS 自带 Python 中；不要在 MCP venv 中安装 qgis/GDAL，也不要把 GISMap 安装到 QGIS Python。

若 `GISMAP_QGIS_ROOT` 指向不存在的路径，提示会要求纠正路径或取消该变量以便继续自动探测；若路径存在但不可用，提示会要求指向真正的 QGIS 根目录。配置示例（需在重启客户端或 Worker 前设置；`$work\venv-wheel` 沿用第 3 节，仅做 uvx 时换成实际 venv）：

```powershell
$env:GISMAP_QGIS_ROOT = "D:\Program Files\QGIS"   # 含 apps\qgis-ltr 与 bin\python-qgis-ltr.bat
$env:GISMAP_BACKEND = "headless"
& "$work\venv-wheel\Scripts\python.exe" -c "from gismap_mcp.qgis_env import find_qgis; print(find_qgis())"
```

`GISMAP_QGIS_ROOT` 也可指向 `...\apps\qgis-ltr` 或 `...\bin`（程序会规范化）。各平台目录布局与环境诊断字段见[运行环境诊断](phase12-runtime.md)。缺少 QGIS 的验证应在找不到 QGIS 的干净环境中执行，并归档 `check_qgis_environment` 返回的 JSON 与 hints，不要通过卸载用户 QGIS 来演练。

## 7. 回退到 0.8.2 与配置、工程保留

回退前停止客户端，先按第 2 节核对 `previous/` 中 0.8.2 wheel 的 SHA-256 及版本。个人环境优先为 0.8.2 另建新 venv；若要在已有 0.9.0 的 venv 中回退，使用显式旧 wheel 路径，不要依赖版本自动选择：

```powershell
# 沿用第 3 节变量；若已换终端请先重建 $bundle、$old、$work
& "$work\venv-wheel\Scripts\python.exe" -m pip install --no-index --find-links "$bundle\wheels" --upgrade "$bundle\previous\gismap_mcp-$old-py3-none-any.whl"
& "$work\venv-wheel\Scripts\python.exe" -m pip check
& "$work\venv-wheel\Scripts\python.exe" -c "import importlib.metadata as m, gismap_mcp; assert m.version('gismap-mcp') == gismap_mcp.__version__ == '$old'; print(m.version('gismap-mcp'), gismap_mcp.__file__)"
```

若需保留 0.9.0 首装环境作为证据，请另建 venv。第 5 节脚本已用独立 transition 环境覆盖基线、升级与回退。

回退只替换 Python 包（以及按需恢复配套的 0.8.2 客户端 ZIP），**不要删除或清空**以下用户数据与配置：

- `~/.gismap/presets/`（或 `GISMAP_PRESETS_DIR`），含 `palettes.json`、`layout_presets.json`、`recipes/`、`preferences.sqlite3`；
- `~/.gismap/cache`（或 `GISMAP_CACHE_DIR`）、`~/.gismap/bridge.json`；
- 各客户端配置文件（位置见[客户端接入](client-setup.md)）与用户的 `.qgz` 工程及原始输入数据。

回退前后各记录一次配置与工程哈希并比较，示例：

```powershell
if (Test-Path "$HOME\.gismap") {
    Get-ChildItem "$HOME\.gismap" -Recurse -File | Get-FileHash -Algorithm SHA256 | Sort-Object Path
}
Get-FileHash -Algorithm SHA256 "<用户工程.qgz>"
```

第 5 节脚本的 `--project` 会把给定工程和 `layout_presets.json` 复制到隔离临时目录，设置 `GISMAP_PRESETS_DIR` 并在每个阶段核对哈希未变（报告中的 `protected` 与各阶段 `preserved`）；它不改动原工程和真实 `~/.gismap`。回退后重启客户端，重新确认 17 个工具、`check_qgis_environment`、安装元数据版本 0.8.2，并打开用户工程复查。若因候选包缺陷回退，按[验收标准](acceptance-criteria.md)保留问题现场、复查原始数据和用户配置，将受影响成果标注为待重算，修复后重跑受影响案例。

## 8. PyPI 发布前核对清单

当前分发渠道状态：**仅本地候选包**；未上传 PyPI、未对外发布，也未通过 0.9.0 整版验收。以下项目未执行或未完成时不得勾选，更不能写成“已上架”“已发布”“已通过 G06/B06 或验收”。

### 8.1 本地候选发布前

- [ ] 版本锁定：`pyproject.toml`、`src/gismap_mcp/__init__.py`、`plugin/plugin.json` 均为 `0.9.0`；`previous/` 为 `0.8.2` 且严格低于候选；候选与前版未使用同一版本。
- [ ] 构建与哈希：从冻结提交和干净工作区构建到新目录（`scripts/phase125_release.py --out <新目录>`，已存在目录会被拒绝）；保存 `manifest.json` 与 `SHA256SUMS`，核对 wheel、sdist、客户端 ZIP 的文件名、版本和 SHA-256，以及 wheel 内 METADATA/README、sdist 内 PKG-INFO/内容。
- [ ] 工程质量：按 G05 执行 Ruff、`scripts/check_hygiene.py` 与必测套件，核对 `scripts/release_inputs.py` 是否同步，归档测试结果、提交哈希和跳过项说明。
- [ ] G06 五阶段：按第 5 节在仓库外中文空格路径完成 wheel 首装、sdist 首装、0.8.2 基线、0.9.0 升级、0.8.2 回退；归档 `report.json`、`install.log`、阶段 JSON、GPKG、工具清单，以及 `dist/`、`previous/` 的版本与 SHA-256。
- [ ] B06 uvx 与断网：按第 4 节从本地 0.9.0 wheel 经 `uvx --isolated --offline --no-index --no-cache --find-links wheels` 启动，断网下确认 17 个工具并完成一次真实 500 米缓冲；归档命令、日志与输出。
- [ ] 缺少 QGIS 提示：按第 6 节在无 QGIS 的干净环境验证 `QGIS_ENVIRONMENT_ERROR` / `QGIS_NOT_FOUND`、`hints` 中的安装与 `GISMAP_QGIS_ROOT` 提示，并记录配置路径后的复验结果。
- [ ] 客户端 ZIP 边界：归档静态检查与真实插件加载分开记录；只有实际在目标客户端加载验证后，才能声称客户端插件可用。
- [ ] 渠道状态与措辞：记录“本地候选，未上架 PyPI”；未完成复验与人工签收前，不在 README、发布说明或验收记录中填写已上架、已发布或已通过验收。

### 8.2 仅在真实上传 PyPI 后追加的核对

以下条目只在实际发布后、且要对外宣称“PyPI 可用”时执行；当前 0.9.0 未发布，全部未完成。请在新 PowerShell 窗口执行，不要继承第 3、4 节的 `PIP_NO_INDEX`、`PIP_FIND_LINKS`、`UV_OFFLINE` 等离线设置：

```powershell
# 仅在 0.9.0 实际发布到 PyPI 后执行；现在不要运行或勾选；需在仓库根目录或改好 .venv 路径
$new = "0.9.0"
$py312 = & ".venv\Scripts\python.exe" -c "import sys; print(sys._base_executable)"
$work = Join-Path $env:TEMP ("GISMap PyPI 核对 " + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $work | Out-Null
$env:PIP_CACHE_DIR = Join-Path $work "pip-cache"   # 全新空缓存目录
& $py312 -m venv "$work\venv-pypi"
& "$work\venv-pypi\Scripts\python.exe" -m pip install "gismap-mcp==$new"
& "$work\venv-pypi\Scripts\python.exe" -m pip check
& "$work\venv-pypi\Scripts\python.exe" -m pip download --no-deps --dest "$work\download" "gismap-mcp==$new"
Get-FileHash -Algorithm SHA256 "$work\download\gismap_mcp-$new-py3-none-any.whl"
```

- [ ] 在全新 venv 和全新空缓存中按公布版本安装成功，记录索引、时间与命令；核对安装元数据版本为 0.9.0、17 工具和一次真实缓冲。
- [ ] 将下载的已发布 wheel 的 SHA-256 与本包根 `dist/SHA256SUMS` 中的 0.9.0 wheel 比对，并在验收证据中记录实际哈希；若 sdist 也已发布，同样核对下载物哈希，不得用本地哈希代替已发布物哈希。
- [ ] 将 PyPI 渠道状态、发布物哈希、验证时间与日志写入验收归档；在完成前保持“仅本地候选，未上架”的表述。

## 9. 复验记录模板与停止条件

以下为待填写模板，不代表任何项目已通过：

| 记录项 | 复验后填写 |
| --- | --- |
| 候选 / 前版与提交 | 0.9.0 / 0.8.2；提交 `<commit>` |
| 0.9.0 wheel | `gismap_mcp-0.9.0-py3-none-any.whl`；SHA-256 `<...>` |
| 0.9.0 sdist | `gismap-mcp-0.9.0.tar.gz`；SHA-256 `<...>` |
| 0.9.0 客户端 ZIP | `gismap-client-plugin-0.9.0.zip`；SHA-256 `<...>`；仅归档检查/另做真实加载 |
| 0.8.2 旧 wheel | `gismap_mcp-0.8.2-py3-none-any.whl`；SHA-256 `<...>` |
| G06 证据 | `<证据目录>/report.json`；五阶段工具数、缓冲结果、输入与配置/工程哈希 |
| uvx 断网证据 | 命令、离线目录、17 工具、真实缓冲输出、日志 |
| 缺 QGIS 证据 | `QGIS_ENVIRONMENT_ERROR` / `QGIS_NOT_FOUND`、`hints`、配置的 `GISMAP_QGIS_ROOT` |
| 分发渠道 | 本地候选；PyPI 未上架（如已上传另记 URL、时间与发布物哈希） |

停止条件：出现源数据变化、越权写入、鉴权绕过、科学结果错误或静默丢失复核要求时，立即停止发布；保留问题现场，按第 7 节回退到上个已验证包，复查原始数据和用户配置，将受影响成果标注为待重算，修复后从新目录重跑对应案例与通用检查。

相关工作文档：[验收标准](acceptance-criteria.md) · [Phase 12.5 安装验收（历史）](phase125-install.md) · [客户端接入](client-setup.md) · [发布构建说明](phase12-release.md) · [运行环境诊断](phase12-runtime.md)
