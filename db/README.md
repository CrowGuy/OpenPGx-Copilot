# 本機資料庫（開發與測試）

伺服器的設定見 `docs/postgres-docker-playbook.md`。這個目錄放兩邊共用的東西：`meta` 的編號 migration（`migrations/`）與 Release schema 的 DDL（`release_schema.sql`），以及兩份 Compose 設定：本機用的 `compose.yaml` 與伺服器用的 `compose.server.yaml`（部署方式見 playbook 第 8 節）。

## 啟動

```bash
docker compose -f db/compose.yaml up -d
docker compose -f db/compose.yaml logs migrate   # 最後一行應該是 dev database ready
```

- 在 `127.0.0.1:5432` 起 PostgreSQL 18，包含 `openpgx`（開發用）與 `openpgx_test`（測試用）兩個資料庫。
- `migrate` 服務會把 `migrations/` 裡的每個檔案套用到兩個資料庫，並設定開發用密碼：`etl_writer`／`etl_writer`、`analyst_ro`／`analyst_ro`。再執行一次同一個指令就會重新套用，所以每個 migration 都必須可以重複執行。
- 全部重來：`docker compose -f db/compose.yaml down -v`（會刪除 volume）。

## Load 與 Promote

```bash
pip install "psycopg[binary]"
export PGHOST=127.0.0.1 PGDATABASE=openpgx PGUSER=etl_writer PGPASSWORD=etl_writer   # 或使用 ~/.pgpass
python tools/gwas_release_loader.py load \
  --snapshot-dir raw/gwas_catalog/r2026-08-22 \
  --curation-contract raw/gwas_catalog/contracts/gwas_curation_contract.json \
  --dataset-contract raw/gwas_catalog/contracts/gwas_dataset_contract.json
python tools/gwas_release_loader.py promote --release r2026-08-22 --approved-by "${APPROVER:?先 export APPROVER=\"<審查者的名字>\"}"
```

同一個 Release 不能再 load 一次。Promote 只接受 `candidate`，並在同一個 transaction 內刪除最近 Promote 過的 3 個 Release（`active` 與 `retired`）以外的 `retired` schema；`candidate` 不佔名額也不會被刪；`meta.release` 的紀錄保留。

用團隊成員的身分查詢：

```bash
psql "host=127.0.0.1 dbname=openpgx user=analyst_ro password=analyst_ro" \
  -c "SELECT * FROM gwas.study WHERE study_accession = 'GCST006134'"
```

## Rebuild：從 RawSnapshot 重建 Release schema

`meta` 有紀錄、schema 卻不在的 Release（還原 `meta` 之後，或 Promote 刪掉 schema 的舊 Release）用 `rebuild` 重建，不要刪掉 `meta` 紀錄再 load：核准紀錄會因此遺失（ADR-0008）。

```bash
python tools/gwas_release_loader.py rebuild --release r2026-08-22 \
  --snapshot-dir raw/gwas_catalog/r2026-08-22 \
  --curation-contract raw/gwas_catalog/contracts/gwas_curation_contract.json
```

- 只接受 `meta` 中狀態是 `active` 或 `retired`、而且 schema 不存在的 Release。
- RawSnapshot manifest 的 sha256 與 CurationContract 的版本、sha256 必須和 `meta` 的紀錄相同，否則在寫入任何資料前失敗。CurationContract 改過的話，從 git 歷史取出當時的版本。
- 重建後比對各資料集的列數與 Rejected Row 數量和 `meta` 的 load report；不一致（例如 loader 在 load 之後改版）就 rollback 並列出差異。
- 在單一 transaction 內完成；`meta` 的狀態與核准紀錄不變。重建的是 Active Release 時，`gwas` 的 view 也一起建回來。
- 重建的 schema 照常適用上面的保留規則：最近 Promote 過的 3 個以外的 `retired` Release，重建後只保留到下一次 Promote（`meta` 紀錄不變，需要時再重建）。不要拿它當長期依賴，例如 Release Pin。

## 測試

```bash
python -m unittest discover -s tests
```

測試使用 `openpgx_test`；連不到資料庫或沒有安裝 `psycopg` 時會 skip。要改連其他資料庫，設定 `OPENPGX_TEST_DSN`（`etl_writer`）與 `OPENPGX_TEST_ANALYST_DSN`（`analyst_ro`）。測試會刪除該資料庫中所有 `gwas_r*` schema，並清空 `meta.release`。

## CI

PR 與 push 到 `main` 時，GitHub Actions（`.github/workflows/ci.yml`）依序執行下列檢查，任何一項失敗 CI 就失敗。本機跑同樣的檢查：

| 檢查 | 本機指令 |
|---|---|
| `db/migrations/` 與 `docs/adr/` 的四位數字前綴不重複（各自檢查） | `ls db/migrations \| grep -oE '^[0-9]{4}' \| sort \| uniq -d`，`docs/adr` 同理；沒有輸出才算通過 |
| Lint | `ruff check --line-length 120 tools/ tests/` |
| Migration 可重複執行：`migrate` 服務跑兩次 | `docker compose -f db/compose.yaml run --rm migrate`，執行兩次 |
| 測試：Python 3.11、`psycopg[binary]==3.3.6`、`openpyxl==3.1.5` | `python -m unittest discover -s tests`；最後必須是單純的 `OK`，`OK (skipped=…)` 代表資料庫測試沒有跑，CI 會判失敗 |
