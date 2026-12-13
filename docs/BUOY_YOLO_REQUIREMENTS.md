# 浮标/战斗 UI 识别需求（用户原话整理）

> 记录时间：2026-12-13。用户要求：**一个 YOLO 模型全部实现**，不要拆成多个模型/多套方案。

## 输入
- 游戏客户区原始画面，1920×1080（16:9）。

## 必须识别的目标（全部在一个 YOLO 里）
1. **地图浮标**（3D 世界标记，非小地图）：
   - 识别浮标类型：奇波、蛋、原木、旗子（传送点）等；
   - **浮标本体只有图标本身**；图标下方的距离数字是**独立的距离指示**，旁边的绿色小箭头是**独立的的方向指示**，都不属于浮标本体，不能画进浮标框；
   - 距离靠 OCR 读、方向按屏幕中心/箭头几何计算，与 YOLO 检测分开；
   - 输出浮标相对**屏幕中心**的位置，并判断方向（前/右前/右/右后/后/左后/左/左前，相对镜头）。
   - 真实奇波浮标外观：紫蓝色小生物图标 + 黄色装饰（用户 2026-12-13 截图确认）；蓝色三叉图标是**任务图标**，不是浮标。
2. **怪物血条**（含普通怪、ELITE/Boss 头顶血条）。
3. **锁定图标**（锁定后的红色标记/红点）。
4. **奇波图标**（浮标里的奇波）。
5. **蛋图标**（浮标里的蛋）。
6. **怪物右上角的奇波环**（捕获次数/奇波环）。

## 输出要求
- 每个目标：类别 + 位置（框/点/圆心半径按目标形态）；
- 浮标额外输出：距离（米）、相对屏幕中心的方向；
- 单帧全部目标都要输出，不能只取一个。

## 硬约束
- 模型文件 **<100MB**（GitHub 上传限制）；
- 运行时常驻内存 **≤500MB**；
- 正常用户开着游戏再开识别不能卡；
- 准确率目标 **≥95%**。

## 已确认的标注形态（按目标形态选择）
- 浮标/图标：普通矩形框；
- 细长血条：贴条带的细矩形（高度按实际像素），必要时端点；
- 锁定红点：小框或中心点；
- 奇波环：圆心 + 半径（或紧贴外接框）。

## 当前实现状态（2026-12-13）
- 锚点法（OCR 找距离文字 + 几何）已上线，但**不是**用户要的最终方案；
- YOLO 训练数据集：200 张（59 战斗 + 100 浮标正样本 + 41 负样本），正按本文件改为多类别标注；
- 训练中：YOLO11n，960 输入，目标 12:00 前交付。

## 不可回退清单（检查表）

> 每条都是已确认能力，回归时逐项勾选；任一项被删除或降级即视为回归失败。上文旧记录如与本清单冲突，以本清单为准。

- [ ] **1. 浮标本体只框图标本身**：距离数字、绿色箭头是独立 UI，不得画进浮标框。
  - 回归方式：`tests/test_yolo_buoy.py::test_read_distance_from_synthetic_strip_on_real_frame` 断言距离取自框正下方条带，`tests/test_waypoint_buoy.py::test_has_chevron_detects_green_arrow_in_ring` 断言箭头在图标外环带独立判定；「框内不含距离文字/箭头」缺直接断言，待补测试。
- [ ] **2. 距离必须走框下条带 OCR**：对 YOLO 框下方条带读 `数字m`，4× 读不到再以 6× 重试一次，这条链路不能删。
  - 回归方式：`tests/test_yolo_buoy.py::test_read_distance_from_synthetic_strip_on_real_frame` 覆盖 4× 读取；「4× 失败再 6×」待补测试（断言 `DISTANCE_UPSCALES == (4.0, 6.0)` 且 4× 无结果时以 6× 重试）。
- [ ] **3. 方向必须按椭圆归一化八方向**：取框中心相对屏幕中心，使用 `CX,CY,RX,RY=949,557,760,378`。
  - 回归方式：`tests/test_yolo_buoy.py::test_direction_for_box_uses_ellipse_geometry`（前/右/后）与 `tests/test_waypoint_buoy.py::test_direction_offscreen_uses_ellipse_and_inside_uses_horizontal` 共同锁定该常量与八方向映射。
- [ ] **4. 画面外目标必须保留 chevron 判定**：绿/白箭头（chevron）判定不得删除，且必须合并进 YOLO 面板输出，不允许静默丢弃。
  - 回归方式：`tests/test_yolo_buoy.py::test_offscreen_chevron_is_merged_into_yolo_panel`、`tests/test_yolo_buoy.py::test_detect_runs_anchor_chevron_detection`、`tests/test_waypoint_buoy.py::test_has_chevron_detects_green_arrow_in_ring`，任一删除即失败。
- [ ] **5. 去重后只显示一份**：YOLO 结果与箭头/锚点结果按图标中心 `<30px` 或距离相同合并，面板只显示一份，禁止双层叠加 UI。
  - 回归方式：`tests/test_yolo_buoy.py::test_merge_offscreen_dedupes_same_distance_or_near_icon` 覆盖「同距离」与「<30px」两条分支；`tests/test_yolo_buoy.py::test_publish_offscreen_row_keeps_single_status_panel` 断言只写 `yolo_status`（`"buoy_status" not in captured`）。
- [ ] **6. 类别固定为 7 类**：`buoy_kibo` / `buoy_egg` / `task_icon` / `hp_bar` / `lockon` / `kibo_ring` / `buoy_other`；蓝色三叉=`task_icon`，不是奇波；真奇波=紫蓝色小生物图标。
  - 回归方式：`tests/test_yolo_buoy.py::test_detect_yolo_returns_boxes_inside_real_frame` 断言输出类别属于这 7 类；「蓝色三叉→task_icon、紫蓝色小生物→buoy_kibo」的语义映射待补测试（标注复核参照 `tools/build_yolo_dataset_v4.py` 的 0→2 重映射）。
- [ ] **7. 血条框整条槽**：含空血段，不能只框红色填充段。
  - 回归方式：截图 `.verify/yolo-labels-v5/hp_half_20261213_100432_frame_0068.jpg` 与 `.verify/yolo-labels-v5/build.log` 的 `fill_px=111, total_px=228` 证明框住整条槽；自动断言待补测试。
- [ ] **8. 奇波环定义不变**：`kibo_ring` 指怪物名牌右侧的青色环图标。
  - 回归方式：截图 `.verify/yolo-labels-v5/ring_zoom.jpg` 与 `.verify/yolo-labels-v5/build.log` 的 `"ring_boxes": 2`；自动断言待补测试。
- [ ] **9. 开关位置固定**：「常驻YOLO识别」在地图浮层底栏、常驻HUD 左侧，不在设置菜单。
  - 回归方式：截图 `.verify/yolo-toggle/06-overlay-bar.png`；开关读写由 `tests/test_ui_preferences.py::test_persistent_yolo_defaults_validates_and_patches` 覆盖；位置断言待补测试。
- [ ] **10. 体积与内存上限**：模型文件 `<100MB`，运行内存 `≤500MB`。
  - 回归方式：待补测试（断言 `assets/yolo/buoy_v5/openvino/best.bin` + `best.xml` `<100MB`，并断言 `.verify/yolo-train/bench_openvino.py` 输出的 `peak_wset_MB ≤ 500`）；当前 `best.bin` 实测 37.9MB。
- [ ] **11. 模型轮次固定为 YOLO11s**：不用 n/m/l。
  - 回归方式：待补测试（断言 `assets/yolo/buoy_v5/openvino/metadata.yaml` 的描述含 `Ultralytics YOLO11s`，且训练 `args.yaml` 使用 `yolo11s.pt`，禁止 n/m/l）。
- [ ] **12. 训练数据固定 200 张**：59 战斗 + 100 浮标正样本 + 41 负样本。
  - 回归方式：待补测试（断言 `.verify/yolo-labels-v5/build.log` 的 `total=200` 与 `composition={"combat":59,"positive":100,"negative":41}`）；`tools/build_yolo_dataset_v4.py` 第 164 行已有构建期硬断言。
