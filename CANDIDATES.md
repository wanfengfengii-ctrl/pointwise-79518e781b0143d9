# 双稿返听请求

README.md 有普通场的完整接口。控台和返听台沿用独立 SQLite 库，通过环回 JSON HTTP 交接。先用原 `/open` 开场，以原 `/preview` 在本场登记校样。下文的数值与拍位沿用原来精确分数、整数拍和首个未出拍的定义。

## 从备稿到定稿

领队向控台 `POST /candidates` 发送 `rehearsal_id`、`candidate_id` 和 `drafts`。例如 `{"rehearsal_id":"river-test","candidate_id":"pair-1","drafts":{"P":{"A":1,"B":2},"Q":{"A":3,"B":4}}}`。稿别为 `P` 和 `Q`，每稿恰好两条且两稿的淡变号集合相同。值是本场 `/preview` 返回的校样号。每场最多装妥一单，必须在台端首拍之前且台端没有接纳普通签发。整份材料一起生效。原请求同参重投可续办或取回，换材料或另号重复装妥返回 409。重复装妥不改变已经受理的定稿。

控台向台端 `POST /candidates` 交付同一场和候选号。台端请求的 `drafts` 沿用相同的稿别和淡变号，每个值改为 `{"preview_id":1,"curve":{"start_beat":1,"end_beat":3,"start_level":2,"end_level":6}}` 这样的冻结校样。台端确认返回 200，回送完整的台端请求和 `status: installed`。控台核实整单确认后返回 200，回送原控台请求和同一状态。装妥尚未核实则返回 202，回送原控台请求和 `status: pending_install`。台端实际装妥后就可使用候选稿，即使控台尚未核回。已装妥场次的原 `/issue`、`/stop` 拒绝新增普通动作（409），包括迟到的普通投递。安装结果未明时可以暂缓本场普通写入。台端明确拒绝候选时原普通业务仍可办理。

控台核实装妥后，领队向控台 `POST /selection` 发送 `{"rehearsal_id":"river-test","candidate_id":"pair-1","selection_id":"pick-1","draft":"Q"}`。控台固定一次最终选择并向台端同一路径投递相同请求。台端只接收对应本场已装妥候选的选择。未核实装妥时控台拒绝定稿，换候选、改参、改选或另号重复定稿返回 409。确认已收妥时两端均回送原定稿请求和 `status: selected`（200）。控台可在台端断联时确定唯一选择，未核实台端收妥时回送原定稿请求和 `status: pending_sync`（202）。按同号同参可补送或取回确认。定稿到达台端本身不出拍。

## 现场停淡、实播和复盘

台端 `POST /candidate-stop` 接收 `rehearsal_id`、`candidate_id`、`fade_id` 和 `stop_id`。未收妥定稿时，按执行当时的下一未出拍分别求两个候选的冻结贡献。沿用 V1 规则，曲线窗外的冻结值为零。两值相等才持久受理，立即对两稿生效。已收妥定稿时只按所选稿办新停单。沿用同一淡变只成功停一次的规则。成功返回 200，回送请求字段、`status: confirmed`、`beat` 和 `contribution`。成功同号先按原参取回原首执，改参返回 409。等待的请求返回 202 和 `status: awaiting_selection`，不登记停淡。错场或错候选的请求返回 409。

沿用台端 `POST /tick` 请求和原拍序。未收妥定稿时，分别求两稿在实际现场动作下的下一拍总量。总量不等则返回 202 和 `status: awaiting_selection`，该拍仍未出。总量相等的首执只含 `rehearsal_id`、`candidate_id`、`beat`、`total`、`provenance: pending`。未定稿摘录和标记所带帧采用同一待定表示，意见仍锚定原实播拍。手调按原入口受理。一个等待定稿的停单不妨碍随后合格的实播。候选稿收妥后无需逐拍请求控台。

已收定稿时，`/tick` 从下一未出拍按所选稿继续。候选场的定稿后帧使用原帧字段并增加 `candidate_id`、`draft` 和 `provenance: selected`。`/excerpt`、`/mark` 和新闭场件使用该表示。摘录里的共用拍仍采用原实播总量和出拍时的手调，分项来自所选稿及当时有效的停单，`preview_id` 对应所选稿的原校样。`source` 沿用普通帧的 `plan` 或带实际 `stop_id` 和生效拍的 `hold`。未收定稿时新 `/close` 返回 202 和 `status: awaiting_selection`，此次不存闭场件。原欠拍摘录仍返回 409，`/read` 查不到成册件仍返回 404。已签闭场件仍按原号取回冻结原件。

## 复演

`examples/candidate_rehearsal.json` 的每条曲线是 `[start_beat,end_beat,start_level,end_level]`。两稿前三拍的总量都是 8。第 1 拍前停 A 时应等待，因为两稿的 A 分别为 2 和 6。先播第 1 拍再停 A，两稿都在第 2 拍冻结 4。第 2 拍仍播 8，第 3 拍先等待。定稿 P 时续播 6，定稿 Q 时续播 10。Q 的首拍仍应读到总量 8、A 为 6 且无停单出处，第 2 拍起则可查到同一个停单首执。

`python3 -B candidate_lab.py probe` 用原接口分别把 P 和 Q 当作普通场运行，供对照两条单稿实播链。`python3 -B candidate_lab.py verify` 先运行原回归，再发双稿请求核对装妥和定稿失答、重开、停淡和闭场。`python3 -B candidate_lab.py demo` 展示两种定稿的现场返回与复盘。这两个双稿入口需要本题功能。完成后将它们接入 `.pointwise-runtime.json` 的 `verify` 与 `demo`。保留清单中的 `version: 1` 与 `kind: api`，`setup` 是准备命令的 argv 列表，`start`、`verify` 与 `demo` 各是一条 argv，`readiness_path` 指向控台就绪路径。启动参数使用 `${POINTWISE_HOST}` 和 `${POINTWISE_PORT}`，服务只监听 `127.0.0.1`。启动行报告控台及返听台各自地址。
