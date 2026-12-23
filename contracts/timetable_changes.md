# M43 单次课程调课

用户2026-10-16：调课定位到某天的具体课程节次，支持拖动到另一时段及跨周。
目标已有课程时阻止移动；不做假期自动顺延。整日follow规则保留为调休，不能替代单课调课。

## 边界与接口

独立模块`ky/timetable_changes/`拥有个人调整记录、移动校验与撤销。
M18仍拥有原课表解析和预算计算；经M43公开读取端口应用覆盖，所有下游取得同一有效课表。
M43不加载M18，写入端口接受调用方一次加载的calendar，避免依赖环与重复读取。

- `load_course_changes(workspace, base_sources)`：只读调整集，未登记返回None。
- `move_course(workspace, calendar, request, *, request_id, expected_sources=None)`：保存一次移动。
- `undo_course_move(workspace, calendar, *, request_id, expected_sources=None)`：撤销最近未撤销的移动。
- `reset_course_changes(workspace)`：显式清除覆盖，原记录先留恢复备份；只在用户要求重置时调用。
- `CourseSlot`：实际日期/节次，原始日期/课程序号/节次，学期和名称。
- M18新增公开`TimetableCalendar.course_slots(day)`：当前每节课程与稳定原始身份。

M0可选登记`state.timetable_changes`目录，仅登记在本地补充文件。
原课表不改写。调整集存于单个`changes.json`，包含原输入来源、顺序修订和操作事件。
每次事件记录移动前后位置；撤销记录反向事件，历史不删除。
写入前备份当前字节并读回验证，使用M4公开原子替换；写失败或睡眠重试不产生半份调整。
持久化request_id用于重试幂等；不同输入不得复用。来源变化时拒绝套用旧调整，提示恢复原课表
或清除/重新确认调整；清除公开端口留可恢复存档，不静默丢弃。

## 生效规则

按实际发生日期定位一节课程，follow日期上的课程以该实际日期为身份的一部分，
不改动被借用日期。follow只借用目标日期的原始基本规则，再叠加实际发生日自己的调整；
移动被借用日的课也不改变follow日，双向隔离。名称相同或时间重叠的课仍以原始课程序号区分。
可以移动一节；多节连上的课程可选择整段，目标从落点开始保持节数与连续节次。
同一学期内支持跨周，超过学期或学校节次边界拒绝；不自动扩大学期。
先从有效源位置移除拟移动部分，再检查目标重叠，允许同一课程在本日重新定位。
原位放下不写新事件。遇冲突整次拒绝，原位置不变，绝不交换或覆盖已有课程。
已移课程可继续拖动、跨周或撤销，不能重复生成同一课。
撤销按最近未撤销事件的已验证前态逆转，不复用普通移动的冲突拒绝，
因此可以恢复原课表本来就存在的重叠；状态或修订不匹配时拒绝，不改记录。

M18按调整后的节次重算课程、大节占用、空闲区间和可学习分钟，保留手填时间优先级。
已有正式课程、历史学习完成记录不自动重写。既有follow/no_class继续读取；
拖入no_class日的显式课程可以上课，该日不再声称整天无课。
没有调整的日期继续走原计算路径，不改旧周课表读取和导入文件格式。

## 网页交互

周课表增加调课模式，正常与调课视图均按学校档案blocks的大节和课间空档显示。
用户2026-10-16后续明确：连上的课整块移动，移除“只移动一节”入口。
同一大节内同一连续课程只显示一张卡，跨两个大节的课分别成卡，不把两个大节一同拖走。
网页POST必须对应当前显示的完整课块，只能放到可容纳该课块的大节起点。
底层逐节身份与既有调整记录保留，旧操作仍可展示和撤销，不改写个人记录。
调课文字16px、课程文字15px；课程卡时刻覆盖该课块实际节次。
拖住课程悬停上一周/下一周箭头，可在同一次拖动中切周并落下；
另提供选中课程后切周、点击目标的替代入口，便于不便拖动时操作。
保存成功后以后台读回的表格为准；失败恢复旧显示并提示原因。
提供撤销最近移动。页面陈旧或课表已变化时拒绝提交并提示刷新，不覆盖新状态。
POST复用M16锁和提交令牌，GET只读。只保存用户实际操作，验收使用合成课表。
移动request精确为`origin, source_date, source_period, target_date, target_period, count`，
origin为`[semester, origin_date, course_index, origin_period]`；日期为ISO字符串，
节次和节数为正整数。HTTP额外带token，undo带token及view_date，均拒绝多余字段。

## 最小验收

新增`tests.contract.test_timetable_changes`与`tests.contract.test_web_timetable_changes`：
单节与整段、跨周、同日、重复移动/幂等、冲突无写入、撤销、follow双向隔离/no_class、
撤销恢复原有重叠、学期/节次越界、失效页面、写失败重试、原课表不变、预算/空档同步和GET只读。
受影响原课表读取仅跑`tests.contract.test_web_dashboard.WebDashboardTests.test_timetable_uses_calendar_follow_and_no_class_and_shows_gap_rows`。
M38新增前端文件留档后，定向跑`tests.contract.test_layout_versions`。
不跑全量或冒烟，不提交。改前/验证后M38留档，实际拖动与跨周在隔离合成服务核对。
大节展示后续仅跑受影响的`tests.contract.test_web_timetable_changes`，增加跨大节课程分卡、
课间空档、大节起点落点与拆半/中途落点拒绝验收。
