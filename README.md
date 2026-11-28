# pairwise-flipbook

## 领域

游戏、图形与多媒体

## 主题

手翻书的页片曲率与图集代际

## 说明

翻页角按物理时间推进、页片曲率按跨帧姿态重建、图集槽按代际分配。

初始状态下 `graphics/flipbook.py` 中所有函数抛出 `NotImplementedError`，测试全部失败。
修复实现后运行：

```bash
python -m pytest -q
```

期望全部通过。
