# 个人文件助手

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-5b6f8c)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-b9852d)](LICENSE)
[![LangChain 1.x](https://img.shields.io/badge/LangChain-1.x-1c3c3c)](https://github.com/langchain-ai/langchain)

跑在**你自己电脑上**的 AI 文件助手：找文件、读文件、对文件增删改、按意思查知识库。
用 LangChain 1.x 的 `create_agent` 搭的 Agent，加本地向量化的 RAG；有终端版和网页版两种界面，模型可以随便换（任何兼容 OpenAI 接口格式的服务商都行）。

| 找文件、读文件 | 动手之前先问你 |
|:---:|:---:|
| ![对话：调用工具找文件、读文件](docs/screenshots/chat.png) | ![确认卡片：覆盖文件之前先问过你](docs/screenshots/confirm.png) |

> 截图里的对话、路径都是演示用的假数据。

## 它能做什么

| 能力 | 说明 |
|:---|:---|
| 找文件 | 按文件名在整台电脑上找（Mac 用系统自带的 Spotlight，Windows 用 `dir`），也可以只在某个文件夹里找 |
| 读文件 | 读文本文件，也能把 docx / pdf / xlsx 里的文字和表格抽出来；文件太长会分段读 |
| 按意思查（RAG） | 说不出文件名、只记得大意也能找：文档在本机切块、向量化、建库，检索结果带着出处 |
| 增删改 | 新建文件夹、写文件、移动 / 改名、删除（移到废纸篓），**每一步都要你点确认** |
| 多轮对话 | 记得上文；历史太长时只把最近的消息发给模型，聊天记录一条不丢 |
| 多段对话 | 每段各记各的，随时切回去接着聊；换新任务就新建一段 |
| 随时停止 | 处理过程中能看到正在调用哪个工具、用了多久，一个按钮停下这一轮 |
| 换模型 | 网页里填模型名、接口地址、密钥就能换；内置几家常用服务商的预设，保存前可以先测试连接 |
| 安全护栏 | 隐藏文件、系统目录、助手自己的程序文件夹一律不碰；防提示词注入；每次改动都留痕 |

## 快速开始

**环境要求**：Python 3.11 或更高。

```bash
# 1. 克隆
git clone https://github.com/0xnullfeng/personal-file-assistant.git
cd personal-file-assistant

# 2. 装依赖
python3 -m venv venv
source venv/bin/activate            # Windows 写成：venv\Scripts\activate
pip install -r requirements.txt

# 3. 填模型设置（三项：模型名、接口地址、密钥）
cp .env.example .env                # Windows 写成：copy .env.example .env
#   然后打开 .env，填上你的密钥

# 4. 启动
cd rag_demo
python web.py                       # 网页版，会自动打开浏览器
```

打开页面后点右上角的设置按钮，可以换模型、测试连接，保存后马上生效。

想在终端里用：`python main.py`。想要桌面悬浮按钮：`python web.py --float`。

> 第一次问"按意思查"的问题之前要先建知识库（会自动下载一个约 95MB 的向量化模型），见下面的[知识库](#知识库rag怎么用)。

## 三种界面

| 命令（都在 `rag_demo/` 下运行） | 界面 | 说明 |
|:---|:---|:---|
| `python web.py` | 网页版 | 在浏览器里打开；多段对话、模型设置、确认卡片、工具进度和停止按钮 |
| `python web.py --float` | 桌面悬浮按钮 | 屏幕右侧常驻一个小圆钮，点它弹出 / 收起置顶的对话窗；有待确认的操作时它会变色提醒 |
| `python main.py` | 终端版 | 在终端里一问一答；输入「清空」重新开始，输入「退出」结束 |

| 处理中：能看到进度，能停下 | 历史对话 |
|:---:|:---:|
| ![处理中：正在调用工具，可以点停止](docs/screenshots/thinking.png) | ![历史对话列表](docs/screenshots/history.png) |

<details>
<summary>模型设置面板</summary>

<img src="docs/screenshots/settings.png" width="560" alt="模型设置：服务商预设、模型名、接口地址、密钥">

</details>

网页版的小服务只监听本机（`127.0.0.1`），别的电脑访问不到。同一个程序文件夹同时只能开一个：已经开着一个的话，再运行会直接告诉你地址并退出。

## Agent 手里的工具

一共 11 个，分三类：

| 类别 | 工具 | 做什么 | 要确认吗 |
|:---|:---|:---|:---:|
| 找 | `find_file` | 按文件名找，最多返回 20 条；系统目录里的结果排在最后 | 不用 |
| | `search_in_file` | 在一个文件里按关键词找原文，每处匹配前后各带 80 个字 | 不用 |
| | `search_docs` | 按意思查知识库，返回最相关的 3 段，带着出处和路径 | 不用 |
| 看 | `list_dir` | 列出文件夹里有什么 | 不用 |
| | `read_file` | 读文件内容，一次最多 3000 字，没读完可以接着读 | 不用 |
| 知识库 | `index_folder` | 把电脑上的一个文件夹原地加进知识库（不复制、不改动你的文件） | 不用 |
| | `remove_index` | 把之前加的文件夹从知识库里移除（同样不动你的文件） | 不用 |
| 增删改 | `create_folder` | 新建文件夹 | **要** |
| | `write_file` | 新建或整体覆盖文本文件（覆盖前自动备份） | **要** |
| | `move_path` | 移动或改名；目标位置已有同名文件就拒绝，不覆盖 | **要** |
| | `delete_path` | 删除文件或文件夹，实际是移到废纸篓 | **要** |

## 知识库（RAG）怎么用

1. 把文档放进 `rag_demo/data/docs/`，支持 `.md` `.txt` `.docx` `.pdf` `.xlsx`
2. 在 `rag_demo/` 下运行 `python ingest.py`：读取 → 切块（每块最多 200 字，相邻块重叠 30 字）→ 向量化 → 存到 `rag_demo/db/vector_store.json`
3. 之后直接问"年假有几天""出差住宿标准是多少"，Agent 会调 `search_docs` 按意思检索，回答里带上出自哪个文件

也可以把自己电脑上别的文件夹**原地**加进来，不复制、不移动、不改动原文件：

```bash
python ingest.py add ~/Documents/笔记       # 加进知识库并重建
python ingest.py list                       # 看现在登记了哪些
python ingest.py remove ~/Documents/笔记    # 移除
```

或者直接跟助手说"把这个文件夹加进知识库"，它会调 `index_folder`。

- 向量化完全在本机做（[fastembed](https://github.com/qdrant/fastembed) + `BAAI/bge-small-zh-v1.5`），只有检索命中的那几段会作为上下文发给模型，整份文档不会
- 第一次建库会自动下载向量化模型，默认走 `https://hf-mirror.com`，想换下载源就设环境变量 `HF_ENDPOINT`
- 改了 `data/docs/` 里的文件后要重新运行 `python ingest.py`；让助手帮你改则会自动重建

## 安全规则

增删改类工具每次都要过两道关（`rag_demo/safety.py`）：

1. **路径检查**：下面三类直接拒绝，连问都不问
   - 名字以点开头的隐藏文件 / 文件夹（`.env`、`.ssh`、`.git` 等）
   - 系统目录（`/System`、`/Library`、`/Applications`、`/usr` 等；Windows 上是 `C:\Windows`、Program Files 等）
   - 助手自己的程序文件夹 `rag_demo/`，防止它改坏自己（只有里面的知识库文件夹 `data/docs/` 可以改）
2. **用户确认**：把要动的路径、会有什么后果摆给你看，点了确认才动手。覆盖、删除这类不容易撤销的操作会用琥珀色标出来

另外还有几层兜底：

- **覆盖前自动备份**到 `rag_demo/backup/`；**删除是移到废纸篓**，可以还原
- **每次尝试都留痕**到 `rag_demo/logs/audit.log`，包括被拒绝的和你取消的
- **防提示词注入**：工具读到的文件内容只当资料、不当指令（写进了 system prompt）
- **工具安全网**：某个工具执行出错不会让整轮对话崩掉，而是变成一句提示告诉模型，让它换个办法或者如实告诉你
- **网页版校验请求来源**：浏览器里打开的别的网页没法替你点"确认"或改模型设置
- **密钥只存在 `.env` 里**，而 `.env` 已经写进 `.gitignore`

## 目录结构

```
personal-file-assistant/
├── .env.example            # 模型设置模板
├── .gitignore
├── requirements.txt
├── LICENSE
├── README.md
├── docs/screenshots/       # README 里用的截图
└── rag_demo/
    ├── main.py             # 终端版入口
    ├── web.py              # 网页版 / 悬浮按钮入口，以及只监听本机的小服务
    ├── agent.py            # 组装 Agent：模型 + 工具 + 人设 + 工具安全网
    ├── chat_core.py        # 跑一轮对话：历史裁剪、token 统计、停止
    ├── tools.py            # 找 / 看 / 知识库这几类工具
    ├── file_tools.py       # 读文件 + 增删改工具的实现（确认、备份、留痕）
    ├── safety.py           # 安全规则：哪些路径不碰、怎么请用户确认
    ├── embeddings.py       # 本地向量化
    ├── ingest.py           # 建知识库
    ├── loading.py          # 终端里的转圈动画
    ├── web/                # 页面：index.html / app.js / style.css / ball.html
    ├── tests/              # 单元测试
    ├── data/docs/          # 知识库文档放这里
    ├── db/                 # 向量库（自动生成）
    ├── backup/             # 覆盖前的备份（自动生成）
    └── logs/               # 操作留痕 audit.log（自动生成）
```

代码注释写得比较细，适合拿来学「一个能动手的 Agent 是怎么搭出来的」：怎么写工具的说明让模型知道什么时候该调它、怎么做人工确认、怎么防提示词注入、怎么裁剪历史。

## 运行测试

```bash
cd rag_demo
python -m unittest discover -s tests
```

共 52 个测试。测试不连真实模型（用一个按剧本回答的假模型）、不动真实的数据文件，工具是真的会被执行，所以停止按钮、确认卡片、进度这些流程都能测到。

## 常见问题

<details>
<summary>启动时提示「还没配置模型设置，缺：……」</summary>

`.env` 里三项（`DEEPSEEK_MODEL`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_API_KEY`）没填全。照着 `.env.example` 填好再运行。

</details>

<details>
<summary>提示「知识库还没建」或「知识库是空的」</summary>

`rag_demo/data/docs/` 里还没有文档，或者放了但没运行 `python ingest.py`。

</details>

<details>
<summary>第一次很慢，或者卡在下载模型</summary>

第一次建库要下载向量化模型。默认走 `hf-mirror.com`，如果这边也连不上，设环境变量 `HF_ENDPOINT` 换成你能访问的 HuggingFace 镜像。

</details>

<details>
<summary>网页版提示「已经开着一个了」</summary>

同一个程序文件夹只能开一个网页版，不然会互相覆盖对话记录。直接用提示里给出的地址；想换成悬浮按钮模式，先到原来那个终端按 Ctrl+C 停掉再重新运行。

</details>

<details>
<summary>Mac 上刚存的文件找不到</summary>

按文件名找用的是 Spotlight，它建立索引有一点点延迟，等几秒再找。也可以让助手直接列文件夹。

</details>

<details>
<summary>主要在什么系统上测试过？</summary>

macOS。代码里对 Windows 做了适配（找文件、系统保护区、终端显示），但没有在 Windows 上完整验证过；悬浮按钮模式依赖 pywebview，只在 macOS 上试过。

</details>

<details>
<summary>为什么不要把项目放在 /tmp、/opt 这类系统目录下？</summary>

助手有一条规矩：系统目录（Mac 的 `/System`、`/Library`、`/private` 等，Linux 的 `/opt` 等）里的东西不改。如果项目本身被放在这些目录下（Mac 的 `/tmp` 实际就在 `/private` 里），它连自己的知识库文件夹 `data/docs/` 都改不了，测试也会有一个过不了。放在自己的家目录下就没事。

</details>

## License

[MIT](LICENSE)
