# P5.1 制图耗时与返回体积

日常单图和多面板图可在 create_map_layout 中传入以下 quality_loop 参数。

```json
{"mode":"standard","dpi":600,"compact":true,"reuse":true}
```

| mode | 预览策略 | 适用情况 |
| --- | --- | --- |
| fast | 直接生成正式图，显式位置反馈会恢复候选比较 | 已经验证的固定模板 |
| standard | 基础版无警告、无布局问题、无需复核、无需缩字、图框占比至少 60% 且无需移动图饰时提前结束 | 日常制图 |
| publication | 渲染三至四个候选并评分 | 稿件精修及旧调用 |

三种模式均回读工程并以指定 DPI 导出 PNG 和 PDF，附带 QGZ、QPT、审图 JSON 与 HTML。快速模式没有可供比较的预览，不能以此推断其他方案能保留多少注记。
为了兼容现有脚本，未指定 mode 时保留完整候选比较，未指定 compact 或 reuse 时对应开关关闭。整套论文任务使用原有 paper 选项。

## 复用边界

仅在同一个工作进程内保留最近 8 个成功请求的记录。相同请求包括输出路径。
只对本地 GeoPackage、GeoJSON、Shapefile、GeoTIFF 尝试复用。输入、常见伴随文件、
预设和已登记成果按 SHA-256 校验。外部 QML、样式文件输出、活动 GeoPackage 写入日志等会绕过复用。
reuse_status 会返回 hit、miss、bypass 或 off。命中时 preview_count 是原任务的预览数。
大型数据的读取时间随文件体积增加。依赖实时表达式、字体变化或其他外部资源时关闭复用。
请为手动编辑的工程保留独立文件。校验失败后会按原请求重新出图。
compact 仅压缩返回值，详细评分可在 quality_path 查看。视觉模型审图仍会独立调用。

## 复测

在 GISMap 环境中运行以下命令。请求 JSON 使用工作进程的 create_map_layout 参数，使用绝对图层路径。
选择新的输出目录。自定义模板需要预先设置 GISMAP_PRESETS_DIR。

```sh
python scripts/benchmark_cartography.py request.json new-output-dir --repeats 5
```

脚本先启动工作进程，随后对比原有流程与三个模式。每个模式测一次首次生成，
再记录相同请求的复用中位数，并对最终 PNG 的尺寸和所有 RGBA 像素做哈希比较。
benchmark.json 中 response_bytes 是工作进程返回值按 UTF-8 JSON 编码的字节数。
结果不包括模型推理、MCP 宿主包装、进程启动或计费信息。首次出图耗时受系统负载和文件缓存影响。
