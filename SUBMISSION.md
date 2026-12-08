# 素材检索与结果导出

工作分支为 `quiz/asset-search-export`，基于题目仓库的 `3aa137ccde6f981981582f6f71b81448c72a9dab` 开发。最终提交是该分支的 HEAD，可在交付目录运行 `git rev-parse HEAD` 查看。[评审仓库](https://github.com/xzrahu/AI-Engineer-Quiz) · [开发分支](https://github.com/xzrahu/AI-Engineer-Quiz/tree/quiz/asset-search-export)

## 运行与复现

在仓库根目录运行以下 PowerShell 命令。需要 Python 3.10+、支持 FTS5 和 JSON 函数的 SQLite，以及 `uv`。

```powershell
uv venv --python 3.12
uv pip install -e '.[dev]'
$env:KEEPSTACK_AI_ENABLED = 'false'
$env:KEEPSTACK_OCR_ENABLED = 'false'
$env:KEEPSTACK_DATA_DIR = 'data/quiz-demo'
$env:KEEPSTACK_HOST = '127.0.0.1'
.venv\Scripts\python.exe -m keepstack seed --search-demo
.venv\Scripts\python.exe -m keepstack
```

在 macOS 或 Linux 上用 `export` 设置同名环境变量，并用 `.venv/bin/python` 代替 `.venv\Scripts\python.exe`。选一个空数据目录运行 Seed。数据库和演示图片会在本机生成。

1. 打开 [本地 Keepstack](http://127.0.0.1:8000)，以演示账号 `admin` / `admin` 登录。
2. 在 Library 搜索 `harbor`，选择 `Harbor Outreach` 集合及 `Image` 类型。用 **Include tags** 分别添加 `approved`、`campaign`，用 **Exclude tags** 添加 `internal`。每个标签用 **Add** 或 Enter 确认。
3. 选择 **Created, oldest first**。应显示 30 条结果，第一页 24 条，第二页 6 条。部分素材创建时间相同，可验证两页之间无重复或遗漏。
4. 在第二页点击 **Export CSV**。文件应有 30 行数据，顺序等于两页拼接。首条素材的描述包含中文、双引号、逗号和换行。打开素材详情编辑标题、描述或标签后，重新检索并导出即可核对更新。

## 实测

- `.venv\Scripts\python.exe -m pytest -q` 在 Windows、Python 3.11 下运行，34 项通过，2 项因缺少可选本地视觉模型和 Tesseract 跳过。当前 FastAPI 和 Starlette 版本发出 3 条弃用提示。
- Edge 实测通过登录、组合筛选、翻页、切换排序后回到首页、第二页全量下载、标题和标签编辑、下载失败提示、列表失败后重试、旧请求晚到和 390 像素宽布局。
- 集成测试通过真实 API 在临时 SQLite 中生成数据，覆盖同时间排序、导出一致性、中文及特殊字符、空表头、分页校验、鉴权和修改后的索引。

## 实现与限制

- 列表和导出共用查询条件及排序。保留现有 FTS5 索引字段与分词，空白关键词不限制结果，只有标点且无法生成检索词时返回零条。创建时间相同时按内部素材 ID 同向排序。
- 标签完整名称匹配，沿用去除首尾空白和转小写的规则，重复标签只算一次。素材或标签的修改与相应 FTS 更新在同一 SQLite 事务内提交。
- CSV 使用 UTF-8 BOM、标准 CSV 转义和固定表头；`tags` 列是按标签名排序的 JSON 字符串数组，无标签时为 `[]`。列表使用偏移量分页，导出同步在内存中生成，适用于题目规模。并发编辑期间不同请求可能看到不同结果。
- 搜索页面提供关键词搜索。保留原有语义搜索 API 及素材详情的相似素材功能。未引入运行时依赖或外部服务。
