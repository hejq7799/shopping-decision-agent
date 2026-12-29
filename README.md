# 国内购物决策 Agent

基于 Vue 3、TypeScript、FastAPI 和 LangGraph 的互动购物工作流。支持数码、鞋服、户外等品类，用户可连续补充预算、收货地、到货时限和偏好。

## 第一次运行

需要 Python 3.10+、Node.js 20.19+（或 22.12+）。打开两个终端。

终端一，启动后端：

```bash
cd shopping-decision-agent
python3 -m venv .venv-shopping
source .venv-shopping/bin/activate
python -m pip install -r requirements-shopping.txt
cp .env.example .env
python -m uvicorn app_main:app --app-dir app --host 127.0.0.1 --port 8000
```

终端二，启动前端：

```bash
cd front/agent_front
npm ci
npm run dev
```

访问终端输出的网址，通常为 http://localhost:5173。前端将 `/api` 转发到后端 8000 端口。如果旧项目占用这些端口，先在其终端按 Ctrl+C 停止，再启动本项目。

以后启动后端，只需进入项目目录、激活 `.venv-shopping` 并执行 uvicorn 命令；前端执行 `npm run dev` 即可，无需重复安装。

## 按顺序体验

保持页面左侧“演示模式”，依次发送：

1. `想买耳机`：应追问预算和收货地。
2. `预算 1500 元，寄到中国上海`：应读取耳机案例的四个候选，首选案例商店 A；资料不全的 D 标为待核实。
3. `3 天内到`：5 天的 A 不符合时限。
4. `更重视退货`：支持上门取件的 C 排在前面。
5. `预算改成 100 元`：应明确没有可确认满足条件的方案。
6. `预算改成 2000 元，取消时限，价格优先`：重新选择 A。
7. 点击“新建购物会话”，发送 `更重视退货`：应重新询问商品、预算、收货地，不能继承上一会话的耳机。

也可用首页“跑鞋”“帐篷”示例体验各自独立的商品案例。案例资料保存在 `app/shopping/demo_catalog.json`，每组都有不同的价格、配送、退货条件和待核实字段；修改预算或偏好会重新比较同一组资料。没有对应案例的商品不会套用其他品类的价格。演示模式使用有限的中文规则解析；不识别的自然语言表达请切换联网模式。演示中的商品、商店、价格、运费、配送和退货条件全部是虚构测试数据，不能用于实际购买。

## 商品比较卡片与页面核查

演示与联网结果会显示对比卡片：商品价、运费、已知费用、到手价、预算、配送、退货、资料来源，以及排除原因和待核实项。演示首选由后端比较结果标记，并显示本轮排序依据；资料不足时不显示首选。完整回答可在卡片下方展开。

联网模式会自动查找商品详情页。发送 `预算改成 1200 元` 等后续需求时，系统会在 15 分钟内复用已读取的候选并重新比较；换商品或收货地会重新搜索。

商品价格只从页面的 `schema.org/Product` 与单一 `Offer` 结构化标记读取；多规格、过期价格或没有币种时标为“待确认”。只有页面明确写出适用于收货国家的运费，才显示运费；不能凭经验推断包邮。人民币商品在已知费用已超过预算时可以排除；运费不全时不会判定为预算内。外币商品不参与人民币到手价比较。页面价格、库存、优惠券和配送资格均需在结算前再次核实。[Google 商品结构化数据说明](https://developers.google.com/search/docs/appearance/structured-data/merchant-listing)、[Schema.org 配送字段](https://schema.org/OfferShippingDetails)

为了限制任意网址访问，后端默认只允许京东、淘宝、天猫、苏宁、当当和唯品会的 HTTPS 商品页；可在 `.env` 用 `SHOPPING_ALLOWED_HOSTS=example.com,example.org` 指定允许的商家域名。禁止本机及内网地址、重定向和过大的页面。部分商家会返回 403/429、要求登录或只在浏览器渲染商品数据；遇到这种情况页面会显示读取失败，不会生成虚构价格。默认关闭 `SHOPPING_ALLOW_MANAGED_EGRESS`，使用标准公网解析。

## 联网模式

在项目 `.env` 配置以下变量，然后重启后端并在页面选择“联网模式”：

```dotenv
DASHSCOPE_API_KEY=你的通义千问密钥
MODEL=qwen-plus
```

模型与密钥仅从环境变量或本地 `.env` 加载；发布包不包含 `config.json`。不要把密钥提交到版本库。

如果页面提示 401，请在项目目录编辑 `.env`，填入各服务控制台提供的有效密钥：

```dotenv
DASHSCOPE_API_KEY=有效的通义千问密钥
MODEL=qwen-plus
```

保存后完全停止并重新启动后端。联网模式只需要 `DASHSCOPE_API_KEY`：千问从自由描述和多轮对话提取需求，并使用百炼内置联网搜索查找页面。搜索固定使用支持联网能力的 `qwen-plus`，可用 `SHOPPING_SEARCH_MODEL` 覆盖；需求提取继续使用 `MODEL`。旧 `.env` 若仍有 `BOCHA_API_KEY`，本购物项目会忽略它。401 表示服务已收到请求，但拒绝了当前密钥；请确认密钥复制完整、属于对应服务账号且仍有效。不要把密钥发到聊天或截图里。

联网模式不受三组演示案例限制，可输入咖啡机、键盘等其他商品。千问通过百炼联网搜索返回来源链接，系统从允许的国内商店中选取最多三个 HTTPS 商品页，读取 `schema.org/Product` 的结构化报价，再生成对比卡片。若首次搜索没有受支持的商店，系统会尝试一次京东商品页定向搜索。模型搜索结果仅用于发现页面，不作为报价证据；页面无法读取时，卡片只显示来源和失败原因，不填入模型回复中的价格。改预算和偏好可在 15 分钟内复用已读取的资料；改商品或收货地会重新搜索。[百炼联网搜索文档](https://help.aliyun.com/zh/model-studio/web-search)

搜索覆盖取决于商店白名单、搜索结果和商品页是否提供可解析的结构化资料，不能保证所有品类都找到可核实的候选。当前尚未对接电商平台的正式商品、优惠券、运费或物流 API；未确认费用、可配送性和时效会标为待核实，资料不足时不显示首选。不会用演示商品替代失败的搜索。请求失败会在页面提示，输入框保留原问题以便重试。

## 工作流与文件

- `app/shopping/product_pages.py`：公开商品页校验、读取与结构化报价提取。
- `app/shopping/workflow.py`：LangGraph 编排 `understand → clarify / retrieve → compare`，需求校验、费用计算、SQLite 会话持久化。
- `app/shopping/demo_catalog.json`：耳机、跑鞋、帐篷的可复现虚构案例商品资料。
- `app/shopping/router.py`：`POST /api/v1/shopping/run` 与 `/stream`（SSE 进度）。
- `front/agent_front/src/App.vue`：购物对话、模式选择、需求摘要、追问快捷按钮和来源列表。
- `tests/test_shopping.py`：多轮修改、隔离、成本、失败路径、API 和流式响应测试。

会话保存于 `output/shopping.sqlite3`，以租户、用户、会话编号和模式区分；商品候选及查询时间也会保存。新建会话生成随机编号；切换模式同时开始新会话。页面刷新会开始新会话，当前还没有历史会话列表。SQLite 版本检查防止并发请求覆盖已有更新。

当前是本地单用户原型，接口中的 user/tenant 字段不是身份认证，部署多人服务前需接入登录鉴权。本发布包仅保留购物接口和健康检查，不包含旧研究/课程模块。购物模式支持 Redis 商品缓存（配置方法见下文），不要求 Postgres 或 Milvus。

## 自动测试

在项目目录并激活 Python 环境后执行：

```bash
PYTHONPATH=app python -m unittest discover -s tests -v
cd front/agent_front
npm run build
```

自动测试使用隔离的临时 SQLite 数据库、模拟商品页与模拟联网服务，不消耗模型配额；真实联网质量需要配置密钥后单独体验。

## Redis 与检索策略自进化

购物模块现在使用 `redis-py` 的 `Redis.from_url` 接入 Redis，通过 `SETEX` 保存 900 秒商品缓存。缓存按完整商品条件和策略版本生成 SHA-256 键，预算与排序偏好不进入键；相同商品条件可跨会话复用。仅缓存成功读取的商品资料，读取失败不会写入共享缓存。SQLite 继续保存会话、检索记录、确认反馈和策略版本；不需要 Redis Stack/RediSearch。

### 启动 Redis

项目目录执行（需要安装 Docker 并启动 Docker Desktop）：

```bash
python -m pip install -r requirements-shopping.txt
docker compose -f compose.shopping.yml up -d redis
```

将 `app/shopping/redis.env.example` 的两项设置追加到项目 `.env`，保留已有百炼密钥：

```dotenv
REDIS_URL=redis://127.0.0.1:6379/0
SHOPPING_REDIS_REQUIRED=true
```

已有 Redis 也可以直接配置其地址，连接密码只能保存在服务端环境中。重新启动后端，在“检索策略学习与版本管理”中查看 Redis 状态。`true` 表示连接失败时明确报错；不配置该项时默认允许降级为 SQLite 会话候选复用，并显示 `unavailable`。此时不能将结果描述为 Redis 命中。

### 完成一次反馈学习

1. 使用联网模式，发送 `想买无线耳机，预算1500元，寄到上海`，再发送 `换成有线的`。
2. 在对应回答下检查“检索决策”和缓存来源。`search` 表示本轮需要新资料，如果 Redis 已有完整条件对应的资料，仍可直接命中缓存。
3. 若本轮仍复用了无线候选，展开“商品不符合要求／纠正检索决策”，填写具体原因，可先点击“千问分析反馈”生成尚未保存的分类建议，再核对并确认类型为“Agent 漏掉了已有要求”，预期动作为“应重新搜索”。仅仅改变购买想法应选择“我改变了需求”，不计为错误样本。反馈不会自动改写购买需求，需要调整条件请继续对话。
4. 打开“检索策略学习与版本管理”，点击“生成候选并回放评测”。有百炼密钥时由千问离线分析已确认反馈，输出受限 JSON 配置；无密钥时使用明确标注的反馈规则归纳，不假称模型学习。
5. 查看反馈案例与独立保留案例的漏搜、多搜次数。只有反馈案例严格改善、两组案例的两类错误均不增加，才能点击“确认启用”。失败候选不会进入在线检索；通过评测也不会自动启用。
6. 启用后，新请求使用新版本，旧版本产生的会话候选及 Redis 键不会跨版本复用。需要撤销时点击“回滚上一版本”。

`baseline-v1` 保留原流程只针对部分字段失效缓存的局限，用于测量和复现；首轮增加品牌、型号作为必须检查的条件。允许学习的增量仅有 `specs`（规格）、`use_case`（用途），不能修改预算规则、执行代码、移除核心条件或无限扩展策略。没有可学习的字段变化时会提示先检查需求提取，而非强行生成新策略。两项都学到后，需要新的真实问题再扩展允许范围。

记录表：`shopping_runs` 保存前后需求、变化字段、动作、原因、策略版本与缓存来源；`shopping_feedback` 保存人工确认案例；`shopping_policies` 保存候选、评测和父版本；`shopping_policy_events` 保存启用/回滚操作。`retrieval_holdout.json` 是不传给候选生成器的固定回归案例。反复使用固定案例会产生适配风险，应持续补充新的独立案例；目前评测只验证检索动作，不代表商品质量或价格准确率。

新增接口：`POST /feedback/draft`、`POST /feedback`、`GET /evolution`、`POST /evolution/propose`、`POST /evolution/activate`，均位于 `/api/v1/shopping`。策略管理是本地单用户开发功能，当前没有管理员身份验证，不能直接开放到公网；部署多用户前需为反馈、策略管理和运行记录增加认证及权限检查。演示模式仍为虚构数据，不参与联网检索策略学习。


## 发布包说明

演示模式无需 API Key；联网模式需要使用者自行配置百炼密钥，调用可能产生费用。新安装的数据库为空，由应用自动创建。Redis 为可选服务，未启动时允许降级。

真实密钥、旧 Git 历史、本机配置、会话数据库和生成文件未包含在此包。许可及来源见 [NOTICE.md](NOTICE.md)，配置说明见 [SECURITY.md](SECURITY.md)。
