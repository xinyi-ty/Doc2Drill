# DOC2Drill QA 隔离测试工作区

本目录专门用于对抗式 QA 验证、工程混沌压测、真实 LLM 语义评测与端到端回归测试

## 隔离纪律

1. **严禁修改业务源码**：QA 阶段所有新增脚本、测试样本、日志与报告仅限写入 `qa/` 目录，禁止修改 `backend/src/` 与 `frontend/src/`
2. **禁止放宽断言**：遇到失败用例不得通过弱化断言“凑绿灯”，必须将完整现场记录至 `qa/BUG_REPORT.md`
3. **运行时数据隔离**：所有测试必须通过 `qa/harness.py` 启动并显式绑定临时目录的 `DOC2DRILL_SQLITE_PATH`，严禁读写 `backend/data/doc2drill.db`
