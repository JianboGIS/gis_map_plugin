# Phase 12.5 Windows 安装验收

仅覆盖 Windows x64、CPython 3.12.14、本机 QGIS 3.44.15 Solothurn 无头模式。未运行桌面插件、其他平台或其他 QGIS 版本。未联网下载、全局安装或发布。

## 0.8.1 本地候选包复现

在仓库根目录用 PowerShell 执行，项目环境需要 Python 3.12 和 pytest。上轮临时目录若已清理，请将 --wheels 指向等价的本机离线依赖目录（含构建依赖）。脚本设置 PIP_NO_INDEX、PIP_FIND_LINKS，并禁用 pip 缓存。

```powershell
$p=Get-Content output_demo/phase12/acceptance-20261214001146/isolated-path.txt
$run = "output_demo/phase125/verify-$([guid]::NewGuid())"
.venv/Scripts/python scripts/phase125_release.py --out "$run/release"
.venv/Scripts/python scripts/phase125_install.py --wheels "$p/wheels" --release "$run/release" --previous output_demo/phase125/release --source output_demo/czt_leisure_suitability --out "$run/install" --qgis "D:/Program Files/QGIS"
.venv/Scripts/python -m pytest -q tests/test_phase125_install.py tests/test_plugin_bundle.py tests/test_phase12_examples.py -k "not real and not desktop"
```

脚本复用 scripts/phase12_release.py 的协议客户端与工具名单。三个独立 venv 和工作目录均位于仓库外，清除继承的 Python、GISMap 和 pip 设置，过滤 PATH 中的仓库路径。每阶段检查 pip check、安装元数据、server.py 所在目录和 sys.path，再直接启动该环境的 Scripts/gismap-mcp.exe。每次生成唯一证据目录，临时环境自动清理。

依据 output_demo/czt_leisure_suitability/CZT_休闲空间适宜性分析报告.md，市界来自阿里云 DataV GeoAtlas，已校正偏移并投影。只读 processed/vectors/czt_cities_proj.gpkg 计算 SHA-256 并复制，QGIS 只接触副本。用 buffer_layer 生成 500 米非融合缓冲。核验 SQLite 完整性、几何头、面类型、EPSG 和数量，未独立复算面积或拓扑。未使用 raw 或 results 目录数据。

## 0.8.1 提交 c28d1ff 复验（2026-12-14）

构建提交为 `c28d1ffa45805805f5b52573372559773d4dd490`。证据根目录为 `output_demo/phase125/verify-c28d1ff-1797207591390/`，包及校验清单位于 `release/`，五阶段记录见 `install/20261214-081953-f1x1c3s9/report.json`。核对了实装包与清单的 SHA-256、wheel 和 sdist 的 README 正文及 wheel 内 Python 源码。

| 文件 | SHA-256 |
|---|---|
| gismap_mcp-0.8.1-py3-none-any.whl | `3cf15a6fe93495bc91913baca27791b111d1e1a6e1d3e20c466acaec4dd099cb` |
| gismap-mcp-0.8.1.tar.gz | `0318b3ddeab2b83297bf706b02a7bc46b14397a34b58824fffb48995d0972789` |
| gismap-client-plugin-0.8.1.zip | `320baad413fc94d4a41e5c65a80fa55d4769c6e401722d062d53406bf7737d82` |

wheel 和 sdist 分别首装，第三个环境使用 `output_demo/phase125/release/` 的 0.8.0 wheel，依次验证 0.8.0 → 0.8.1 → 0.8.0。五阶段均通过 pip check，返回 17 个工具及 QGIS 3.44.15。500 米缓冲均生成 3 个 EPSG:4526 多边形，几何 SHA-256 均为 `40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389`，源文件哈希未变。客户端 ZIP 仅核验归档。

## 0.8.1 历史候选包（c28d1ff 之前）

本机证据位于 `output_demo/hygiene-20261214010101/install/20261214-045505-88eh6_9e/report.json`。两个全新环境分别安装 wheel 和 sdist，第三个环境按 0.8.0 → 0.8.1 → 0.8.0 执行。五次均返回 17 个工具及 QGIS 3.44.15，500 米缓冲均得到 3 个要素，几何 SHA-256 一致，源文件哈希未变。客户端 ZIP 仅做归档检查。

两轮独立构建的三个文件逐字节一致。同版本旧目录 `release-0.8.1` 仅供追溯，请核对 `release-0.8.1-verified` 中的 SHA256SUMS。

| 文件 | SHA-256 |
|---|---|
| gismap_mcp-0.8.1-py3-none-any.whl | `d588177c4273c71336b59ba5f081b79378b851d58f56f9640436e764cd1ca8bb` |
| gismap-mcp-0.8.1.tar.gz | `2d293f68780e8473126a6ed57bfed3423c05b60ef9fcd4fead643143a9ecbd87` |
| gismap-client-plugin-0.8.1.zip | `320baad413fc94d4a41e5c65a80fa55d4769c6e401722d062d53406bf7737d82` |

## 0.8.0 历史构建与验证

构建命令为 `.venv/Scripts/python scripts/phase125_release.py --out output_demo/phase125/release`。此目录已存在，重建请换用新目录并调整验收命令的 --release 参数。构建器拒绝复用目录，仅调用 Phase 12 打包模块中的 Python 和客户端构建函数，校对文件白名单、文件内容、wheel RECORD 及元数据。未调用桌面插件构建或测试。原 0.7.0 目录只读，历史清单中 ZIP 仅核对哈希。

本次修复手工构建的 METADATA 和 PKG-INFO 遗漏 visual 和 dev 可选依赖的问题。两个 0.8.0 安装来源的依赖列表均见 install.log。验证了元数据，未安装可选依赖组。临时目录重复构建，三个发行物、manifest.json 和 SHA256SUMS 逐字节相同。客户端 ZIP 仅检查内容，未启动客户端应用。

|发行物|条目|SHA-256|
|---|---:|---|
|gismap_mcp-0.8.0-py3-none-any.whl|83|456dd7e4eaedaca3d29b02993a81eb73942bf45e224f2fa1f0dadf9185524a54|
|gismap-mcp-0.8.0.tar.gz|81|60dc56e2df1741f644624be50ceddf311cad633189ff9b986c23b312c2a0a267|
|gismap-client-plugin-0.8.0.zip|14|98c2c789d786d7de210ca21900fc285ca93f9a69b76e9c769bccac10affef971|

## 0.8.0 实测结果

证据目录为 output_demo/phase125/install/20261214-003230-vjny0q9i/。report.json 记录文件哈希与版本，install.log 记录离线依赖、真实卸载与安装、模块路径及 pip check。各阶段的 -1 至 -4.json 按顺序保存初始化、工具、环境诊断和分析响应，另存 stderr 和 gpkg。后面三步在同一 transition 环境依次执行，使用原始 0.7.0 wheel（SHA-256 为 1bca4a7753344cd03651028cdf369de48ae736461fdc5cd4784082a4f8bd5b4b）。每步均在仓库外核对模块和安装元数据版本。

|阶段|版本|启动至退出（秒，不含安装）|工具数|
|---|---|---:|---:|
|wheel|0.8.0|11.53|17|
|sdist|0.8.0|11.22|17|
|baseline|0.7.0|12.27|17|
|upgrade|0.8.0|6.94|17|
|rollback|0.7.0|6.30|17|

五次结果均为 3 个 POLYGON，EPSG:4526。几何列按字节排序拼接的 SHA-256 均为 40dfa3adfcf113eb55552283ddd0a1860935b5787cb3bfc7c68d362b95716389。输入副本来源前后均为 029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd。两组发行物前后校验均通过。针对性测试通过 36 项，筛除 3 项。安装与回退验收通过，建议仅进入本地最终验证，未发布。

## 历史记录（0.7.0 同包重装，已由上方跨版本验收更新）

README.md 和 docs/client-setup.md 的 Windows 入口、GISMAP_QGIS_ROOT 与默认 headless 设置符合此次路径。文档主要给出源码可编辑安装，本轮仅验证发行包安装。当前包和回退示例都叫 0.7.0，仅看版本无法区分旧构建。同版本普通安装可能被 pip 跳过。建议暂缓对外发布，先分配唯一区别于旧包的版本、同步安装和回退示例、重新构建并校验。内部复验按 SHA-256 和独立目录识别，保留旧包及对应清单。本次仅对同一 wheel 执行 --force-reinstall --no-deps，未验证跨版本升级或历史回退。未修改版本或发行物。

### 0.7.0 实测记录

证据目录为 output_demo/phase125/install/20261214-002739-bage1mwg/。工作目录为 %TEMP%\安装 验收 v3lp7tnp。SHA256SUMS 中四项运行前后均匹配，两个 ZIP 仅计算摘要。原始市界前后 SHA-256 均为 029e9d23faf62e53690d01b07c9cde30956b8de4b150ef438309a8c1a9cda7cd。

|阶段|启动至退出（秒，不含安装）|工具数|500 米缓冲|
|---|---:|---:|---|
|wheel|13.00|17|3 个 POLYGON，EPSG:4526|
|reinstall|5.59|17|3 个 POLYGON，EPSG:4526|
|sdist|7.48|17|3 个 POLYGON，EPSG:4526|

三个阶段均通过初始化、完整工具名比对、环境诊断和分析。report.json 记录来源、发行物与产物摘要，install.log 含离线构建、依赖检查与导入路径。阶段名后缀 -1 至 -4 的 JSON 分别保存握手、工具清单、诊断和缓冲响应，另存 stderr 和 GPKG。文件摘要不同，补充核对 geometry.txt 中三份几何摘要相同（读取 gpkg_geometry_columns 指定的几何列，按字节排序后拼接并计算 SHA-256）。两项单元测试和 Ruff 检查通过。未发现安装或运行故障。
