# 变更记录

## 1.3.3 — 去掉 PM2.5 传感器对弃用常量的依赖

- `sensor.py` 不再使用 `CONCENTRATION_MICROGRAMS_PER_CUBIC_METER`
  （HA 2027.8 将移除），改用 `UnitOfDensity.MICROGRAMS_PER_CUBIC_METER`
- 无行为变化，实体 ID 不变

---

## 1.3.2 — 窗帘通道不再谎报状态；补建网关设备

### 修复

- **`ty=514` 窗帘通道不再谎报「已关闭」（`cover.py`）**
  - 这类通道是干接点继电器，网关从未驱动真实电机，`level` 恒为 0
  - 原实现 `is_closed = (level == 0)` 会和米家/其他电机实体长期冲突
    （实测：米家显示「已打开 100%」，狄耐克显示「已关闭」）
  - 改为 `assumed_state = True`、`is_closed = None`、`current_cover_position = None`
    → HA 显示「未知」，控制按钮（开/停/关）仍可用作触发通道
  - 附带：追行程的 500ms 轮询增加 45s 上限，避免无回传通道无限轮询

- **补建网关设备（`__init__.py`）**
  - 所有实体都用 `via_device=(DOMAIN, "gateway")` 挂在网关下，但此前从未创建该设备
  - HA 会报 `referencing a non existing via_device ... will stop working`，
    并在 `cleanup.py` 里靠 `_RESERVED` 兜底才没被删
  - 现在 setup 时用 `device_registry.async_get_or_create` 建出「狄耐克网关」，
    `configuration_url` 指向当前网关地址

### 说明

- 实体 `unique_id` 与 `entity_id` 全部不变，无需迁移
- 状态从「已关闭」变为「未知」属预期变化；依赖该状态的自动化应改用真实电机实体

---

## 1.3.1 — 修掉「设备正常下线 / 网关断电」引发重载的风险

1.3.0 的健康自检有一处设计缺陷：读不到设备表时**直接触发重载**。
网关整体断电时重载必然失败，会把「离线」变成「反复重载 + 反复失败的 setup」。

### 修复

- 决策逻辑抽成纯函数 `health.py::health_action()`，明确区分两类信号：
  - 读到表 **且** 指纹变化 → `reload`（配置真的变了）
  - 读不到表 → 只累计失败，达阈值仅 `discover`（**绝不盲目重载**）
- 统计量拆分：`poll_fail`（状态轮询）与 `health_fail`（设备表体检）不再共用计数器
- 发现前先做**低成本探测**：`probe_host(当前IP)`
  - 可达 → 判定为「单个设备掉线/单次读取失败」，**不扫网段**
  - 不可达 → 才扫网段
- 扫网段失败后**指数退避**：600 → 1200 → 2400 → 3600（上限 1 小时），找到即复位

### 验证（`test_health.py`，离线模拟 6 小时 = 72 次体检）

| 场景 | 重载 | 扫网段 |
|---|---|---|
| 单个设备正常下线 | **0** | **0** |
| 网关整体断电 6h | **0** | 18 → **7**（加退避后）|
| 设备表变化一次 | 1 | 0 |
| 成功/失败交替（网络抖动）| 0 | 0 |

---

## 1.3.0 — 实体身份迁移 + 健康自检自动重载

目标：让 HA 像 App 一样「自己发现不对，自己重新同步」，而不是等人去重启。

### 新增：实体身份迁移（`migrate.py`）

网关改 `devNo` 时（如 24:7 → 21:7），旧实体会变成永远 `unavailable` 的孤儿。
1.2.1 的 `cleanup.py` 只保住了区域，实体本身仍是新的。本版补齐：

- `plan_migrations()` 为纯函数（可单测），以「设备名」判同一性：
  旧标识 `light_24_7` + 名字「主卧灯带」== 新标识 `light_21_7` + 同名
- 规划结果应用为：
  - 实体 `unique_id` 就地改写（`entity_id`、区域、历史、自动化引用全部保留）
  - 新设备不存在 → 把旧设备 `identifiers` 改成新标识，平台随后复用该设备
  - 新设备已存在 → 实体挂到新设备，旧设备留空由 `cleanup.py` 收走
- 安全约束：重名设备一律放弃迁移；新标识已被占用则跳过；单条失败不影响其它

### 新增：健康自检 + 自动重载

- 每 `HEALTH_INTERVAL=300s` 拉一次 `speDev.info`，与启动时的**设备表指纹**对比
  - 指纹 = `(ty, nm, ch, na)` 排序后 md5，与顺序无关
  - 变化 → 触发 `async_schedule_reload`，重新走「IP 校验 → 身份迁移 → 设备同步 → 实体重建」
- 状态轮询连续 6 次失败 → 先尝试 IP 重定位；发现新 IP → 写回配置并触发重载
- 防抖：发现冷却 600s、重载冷却 600s，避免抖动引发风暴
- 定时器在 `async_unload_entry` 中注销，避免重载后残留

### 验证

- 迁移逻辑 5 个用例单测全通过（真实故障复现、新设备已存在、名字对不上、本来就健康、重名歧义）
- 线上 `homeassistant.reload_config_entry` 实测：重载后实体全部刷新，
  实体数 36、设备数 35 与重载前一致，无重复、无 `_2` 后缀新增

---

## 1.2.1 — 修复设备编号变化导致的「设备消失」

网关偶尔会给某个设备重新分配 `devNo`（实测：主卧灯带/射灯左/电视灯 由 `24:x` 变为 `21:x`）。
集成用 `devNo_devCh` 拼标识，编号一换就被当成新设备，于是：

- 旧设备留在注册表里，**没有任何实体**
- 新设备拿到了实体，但**没有用户之前设置的区域**
- 房间页按区域过滤 → 用户在 App 里能看到，HA 房间页里却「没了」

### 新增

- 新增 `cleanup.py`：`async_cleanup_stale_devices()`
  - 每次 setup 完成后调用，按当前设备列表计算期望标识集合
  - 旧设备若无实体 → 删除；若与现存设备同名 → **先把区域迁移给新设备再删**
  - 只处理本集成设备，**不碰任何挂着实体的设备**，`gateway` 标识列入白名单

### 数据修复（一次性，已在本机执行）

- 清理 3 个空壳设备（`light_24_7` / `light_24_8` / `light_24_9`），区域迁移到新条目
- 补齐 4 个未归区域的窗帘类设备（主卧窗帘开/关 → 主卧，客卧窗帘 → 客房，客厅窗帘开关 → 客厅）
- 结果：35 个设备全部有区域、全部有实体，重名设备 0

---

## 1.2.0 — 网关 IP 漂移自动发现

网关地址由路由器 DHCP 下发，租约变化后会漂移。此前集成写死 `gateway_ip`，
一旦漂移就表现为「实体还在、状态冻结」，日志反复刷 `query all device status fail`，
必须手工改 `.storage` 才能恢复。

### 新增

- 新增 `discovery.py`：`async_discover_gateway()`
  - 对配置网段做 `/24` 的 TCP 80 扫描（并发 200，超时 0.8s，实测约 2s 扫完）
  - 端口指纹筛选：`80 + 5500 + 5600 + 9800 + 9900`
    （门口机/室内机是 `5500/5555/5600/8080/9800/9900`，**没有 80**，据此区分）
  - 读 `/proc/net/arp`，狄耐克 OUI `bc:f8:11` 的候选优先校验
  - 最终用已保存凭据请求 `/smart/iot.info` 确认身份，读得到才算数
- 启动钩子：`query_iot_info` 失败时自动触发扫描，命中后
  `async_update_entry` 写回 `gateway_ip`（无 update listener，不会触发重载）
- 运行时钩子：连续 6 次轮询失败触发扫描，冷却 600s，避免网关真离线时反复扫网段

### 改进

- `core/assistant.py` 所有 HTTP 请求增加 15s 超时
  - 原来无超时，网关不可达时 executor 线程会被长时间占用
- 新增 `Assistant.probe_host(ip)`：只读 `/smart/iot.info` 校验身份，不改 `gw_ip`

### 注意

- 安装/升级时**备份目录不要放在 `custom_components/` 下**
  - HA 会把 `dnake_home.bak-xxx` 当成组件名去 import，整个集成 setup 会失败
  - 备份请放到 `config/.bak_dnake/` 之类的位置

---

## 1.1.1 — 新增地暖与新风支持

基于上游 `1.1.0`，仅做增量扩展，**不改变任何已有实体的 unique_id 与行为**。

### 新增：地暖（devType 2048）

- 新增 `climate` 实体 `DnakeHeater`
  - 模式：`off` / `heat`
  - 目标温度：16~35 ℃，步进 1
  - 当前温度取网关 `tempIndoor`，目标取 `tempDesire`
- 控制命令：`ctrlDev` + `cmd:airHeater` + `oper:powerOn|powerOff|setTemp`
- 典型设备：`BCAA-3IN1C-072` 三合一面板上 `devCh=3` 的地暖通道

### 新增：新风（devType 16941）

- 新增 `fan` 实体 `DnakeFreshAir`
  - 预设风速：低速 / 中速 / 高速 / 强劲（对应网关 `speed` 0~3）
  - 控制命令：`ctrlDev` + `cmd:airFresh` + `oper:powerOn|powerOff|setFlow`
- 新增 `sensor` 实体 `DnakePm25`
  - PM2.5，`device_class=pm25`，与 fan 挂在同一设备下

### 修复

- `light.py` / `cover.py` / `climate.py` 的 `update_state()` 增加 `self.hass is not None` 判空
  - 上游在 `async_forward_entry_setups()` 之后立即调用 `_async_refresh_states()`，
    此时实体尚未挂到 hass，`async_write_ha_state()` 会抛 `RuntimeError: Attribute hass is None`，
    导致整个集成 setup 失败
  - 触发条件：设备表变化（实体增删）后必然复现

### 兼容性

- 要求 Home Assistant ≥ 2024.x
- `__init__.py` 的 `PLATFORMS` 追加 `FAN`、`SENSOR`，并串联 `load_*/update_*`
- 已有实体（23 灯 / 6 空调 / 2 窗帘）的 `unique_id` 保持不变，升级不会产生重复或丢失
