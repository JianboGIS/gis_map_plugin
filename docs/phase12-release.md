# GISMap 0.9.0 本地候选版

参阅[安装与回退](b06-distribution.md)和[本次验收](acceptance/0.9.0.md)。以下为历史记录。

## GISMap 0.8.1 本地构建与验收

当前支持范围为 Windows x64 和 QGIS 3.44.15 无头模式。面向用户的三件套包括 wheel、源码包和 AI 客户端 ZIP。版本以 `pyproject.toml` 为准，构建时对照 Python 包和客户端清单。项目说明取自仓库根目录 [README.md](../README.md)。早期[需求文档](history/PRD.md)仅供查阅。

## 从源码重建

在项目根目录执行。构建器只接受新目录，已经存在时将 `$out` 改成新的路径，并在后续核验中沿用该路径。

```powershell
$out = "output_demo/phase125/release-0.8.1-verified"
.venv/Scripts/python.exe -m ruff check src scripts tests qgis_desktop_plugin
.venv/Scripts/python.exe scripts/check_hygiene.py
.venv/Scripts/python.exe -m pytest -q tests/test_phase125_install.py
.venv/Scripts/python.exe scripts/phase125_release.py --out $out
Get-Content "$out/SHA256SUMS"
```

模块和资源清单位于 `scripts/release_inputs.py`。新增文件时同步更新清单。测试会打开 wheel 的 METADATA 和源码包的 PKG-INFO，将正文与 README 逐字比对，并检查源码包中包含 README。旧的同版本本地包请按 SHA-256 区分。安装同版本修订包时请使用新虚拟环境，或为 pip 增加 `--force-reinstall`。

## 安装与回退

参阅[客户端配置](client-setup.md)和[安装验收](phase125-install.md)。MCP 版本范围为 `>=1.30.0,<2`。离线复验还需要本地依赖目录、上一版包及长株潭样本。客户端 ZIP 不包含 Python 运行时或 QGIS。

[验收记录](phase125-acceptance.md)区分历史基线与本次范围。历史四包构建器仍供兼容性检查使用，本轮 Windows 发布不包含桌面桥接插件。
