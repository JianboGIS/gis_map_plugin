# Phase 8 视觉复核

在 create_map_layout 的原始参数中加入以下设置，获取本机预览和待核对项。

```json
{"quality_loop":{"vision":"host","mode":"standard","dpi":300}}
```

读取返回的 `vision_review.rounds`。每轮的 `diagnostics` 包含版面越界、丢失标注、未满足偏好、印刷标志以及导出警告。依据实际预览，挑选 `allowed_changes` 中的键和值。再次使用相同的图层和工程参数，给 `quality_loop` 加入 `patch`。

```json
{"quality_loop":{"vision":"host","mode":"standard","dpi":300,
 "patch":{"legend_columns":2,"title_pt":12,"scale_fraction":0.3}}}
```

修订生成新工程，原工程保留。自动判断之前请人工核对两张图。修改数据范围、字段、统计结果或文件名不属于审图补丁。

## 背景和主题分开处理

直接调用时在背景图层对象中指定 `context_layer: true`。论文制图自动将 context、relief 和 background 角色标为背景。常规配方的 background 也会自动标记。仅这些图层允许用 `context_opacity` 同时调整透明度，可选 0.2、0.4、0.6、0.8，数值越大越不透明。普通专题伪彩色图层可单独更换 palette，分类图和背景的配色保留。原有 quality_loop.design 或 visual_feedback 已指定的选项不再向模型开放。

## 请求客户端审图

显式设置 `vision: "sampling"` 后，如果客户端支持审图，最多请求三次判断、生成两个修订版。每轮只向客户端提供当前缩略图、审图提示和前轮反馈。没有 sampling 能力时返回人工复核建议。新增版面越界、标注丢失、重复或不能解码的预览会中止更新。检查 `vision_review.selected` 对应的轮次，其 SHA-256 对应返回预览 PNG 的内容。模型认可后仍需满足本地导出检查。
