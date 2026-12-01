#!/usr/bin/env bash
# 本地等价复刻 .github/workflows/us_data_update.yml 的构建与校验步骤。
# 用于在没有 GitHub 凭据时验证「云端 runner 会执行的每一步」都可跑通。
# 用法： bash scripts/ci_local.sh
set -euo pipefail
cd "$(dirname "$0")/.."
echo "=== [1/5] runtime ==="
python -V
echo "runner=LOCAL_EQUIVALENT  (workflow: ubuntu-latest / python 3.11)"
echo "=== [2/5] pip install -r requirements.txt (no third-party deps) ==="
python -m pip install --disable-pip-version-check -q -r requirements.txt 2>/dev/null || echo "  (pip skipped: standard-library only, as designed)"
echo "=== [3/5] python us_build.py --out public/us_data.json ==="
mkdir -p public
python us_build.py --out public/us_data.json
echo "=== [4/5] python scripts/validate_artifact.py public/us_data.json ==="
python scripts/validate_artifact.py public/us_data.json
echo "=== [5/5] python scripts/privacy_guard.py . ==="
python scripts/privacy_guard.py .
echo "=== CI LOCAL EQUIVALENT: ALL STEPS PASSED ==="
