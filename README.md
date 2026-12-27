# 学伴（xueban-henan）

面向**河南省中小学**（一年级到高三）的 AI 学习辅导网页应用，支持多账号：每个家长注册自己的账号，添加孩子，使用自己的大模型配置，数据按账号隔离。

## 功能

- **账号**：注册、登录、退出；密码 scrypt 哈希存储，登录态为 HttpOnly Cookie；同一来源 IP 对同一账号连续输错 5 次锁定 10 分钟（同一 IP 累计输错 30 次也会锁定），别人无法靠故意输错锁住你的账号。
- **孩子档案**：一个账号最多 5 个孩子，按年级（1–12）匹配学科与知识点。
- **河南大纲知识库**：数学、语文、英语、物理、化学，共 825 个知识点（初稿），按河南在用教材的内容顺序整理，见 `xueban/curriculum/data/henan/`。
- **练习**：选知识点和难度出题。每道题由命题、独立复核两次求解，答案一致才给孩子；支持三级提示、看解答、自动批改。
- **问老师**：拍照或打字带一道题来。孩子先确认题目文字，然后两次独立求解交叉核验参考答案（不一致时由第三次求解裁决，并标明“建议家长核对”），再用启发式对话辅导。
- **错题本**：做错、看解答的题自动入库，按 1、2、4、8、16 天间隔复习，每次出同知识点的新题，连续通过 5 次算掌握。
- **家长中心**：学习报告（每科“稳 / 不稳 / 不会”）、近 7 天统计；**家长提问卡**：根据孩子最近的错题生成通俗说明和 2–3 个口头小问题，家长记录孩子回答情况，作为较弱的证据计入掌握度。
- **掌握度**全部由代码计算，模型不打分。

没有配置大模型时自动使用**离线模拟模型**（只会出、解简单算式），可以完整体验流程。

## 本地运行

需要 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
uv run uvicorn xueban.main:create_app --factory --port 8100
```

Windows 可直接双击 `start.bat`。打开 http://127.0.0.1:8100/ ，注册账号、添加孩子，然后在“设置”里填写大模型接口（OpenAI 兼容）。

运行测试：

```bash
uv run pytest
```

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `XUEBAN_DATA_DIR` | `./data` | 数据目录（SQLite 数据库、上传的图片） |
| `XUEBAN_DATABASE_URL` | `sqlite:///data/xueban.db` | 数据库地址，PostgreSQL 写成 `postgresql+psycopg://用户:密码@主机/库名`（需 `uv sync --extra postgres`） |
| `XUEBAN_SECRET_KEY` | 自动生成到 `data/secret.key` | 用于加密用户的模型密钥，**公网部署必须显式设置并妥善保管** |
| `XUEBAN_SECURE_COOKIE` | `0` | 使用 HTTPS 时设为 `1` |
| `XUEBAN_SESSION_DAYS` | `14` | 登录有效天数 |
| `XUEBAN_ALLOW_SIGNUP` | `1` | 设为 `0` 关闭公开注册 |
| `XUEBAN_ALLOW_PRIVATE_MODEL_URL` | `0` | 设为 `1` 才允许模型接口地址指向本机或内网（如本地 Ollama `http://127.0.0.1:11434/v1`）；**公网部署保持 `0`**，防止用户借模型地址探测服务器内网 |

## 公网部署要点

1. 设置 `XUEBAN_SECRET_KEY`、`XUEBAN_SECURE_COOKIE=1`，建议使用 PostgreSQL。
2. 用 Nginx/Caddy 反向代理并配置 HTTPS，后端监听 `127.0.0.1`：
   `uv run uvicorn xueban.main:create_app --factory --host 127.0.0.1 --port 8100 --proxy-headers`
   （`--proxy-headers` 让后端拿到用户真实 IP，登录锁定按 IP 计数依赖它。）
3. 定期备份数据库和 `uploads/` 目录。
4. 大陆服务器需完成 ICP 备案；应用会收集未成年人的学习数据和作业照片，上线前请准备隐私政策、监护人同意等合规材料。

## 目录

```
xueban/
  main.py            应用入口（create_app）
  config.py          环境变量配置
  db.py / models.py  数据库与数据表
  security.py        密码、令牌、密钥加密
  deps.py            登录校验、资源归属校验
  llm.py             OpenAI 兼容客户端与离线模拟模型
  prompts.py         提示词
  curriculum/        河南大纲知识库（YAML）与加载
  services/          练习、问老师、错题复习、家长提问卡、报告
  api/               HTTP 接口
web/                 前端（原生 HTML/JS/CSS，无需构建）
tests/               接口测试
```

## 已知限制

- 知识库为初稿，单元按内容主题命名，请对照孩子所用课本核对（郑州等地初中数学用北师大版，内容顺序可能不同）。
- 目前只覆盖数学、语文、英语、物理、化学五科；增加学科只需在 `curriculum/data/henan/` 添加 YAML 文件。
- 数据表用 `create_all` 创建，尚未引入数据库迁移工具；修改表结构前请先接入 Alembic。
- 作答以文字为主；拍照识题需要支持图片输入的模型。
