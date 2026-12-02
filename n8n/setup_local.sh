#!/bin/bash
# 로컬 n8n(Docker Compose)에 사람 승인 워크플로를 넣고 켠다. 여러 번 실행해도 된다.
#   bash n8n/setup_local.sh            (n8n 위치가 ~/n8n 이 아니면 N8N_DIR=... 로 지정)
# - 공유 비밀값이 .env 에 없으면 새로 만들어 .env 에 추가한다 (화면에 출력하지 않음)
# - 같은 값을 n8n 자격 증명(Header Auth)으로 등록한다 (n8n 이 암호화해서 보관)
set -euo pipefail
cd "$(dirname "$0")/.."
N8N_DIR="${N8N_DIR:-$HOME/n8n}"
dc() { docker compose -f "$N8N_DIR/compose.yml" "$@"; }

touch .env && chmod 600 .env
if ! grep -q '^BILI_REVIEW_SECRET=.' .env; then
  [ -z "$(tail -c1 .env)" ] || echo >> .env
  { echo "# 사람 승인 에이전트 (n8n/setup_local.sh 가 추가)"; echo "BILI_HUMAN_REVIEW=1"
    echo "BILI_REVIEW_URL=http://localhost:5678"; echo "BILI_REVIEW_SECRET=$(openssl rand -hex 24)"; } >> .env
  echo ".env 에 사람 승인 설정 추가"
fi

.venv/bin/python n8n/build_workflows.py
# 자격 증명은 컨테이너 안 임시 파일로만 거치고 바로 지운다
python3 - <<'PY' | dc exec -T n8n sh -c 'umask 077; cat > /tmp/bili_cred.json; n8n import:credentials --input=/tmp/bili_cred.json; r=$?; rm -f /tmp/bili_cred.json; exit $r' | tail -1
import json, re
secret = re.search(r"^BILI_REVIEW_SECRET=(\S+)", open(".env", encoding="utf-8").read(), re.M).group(1)
print(json.dumps([{"id": "biliReviewAuth01", "name": "B站人工审批密钥", "type": "httpHeaderAuth",
                   "data": {"name": "X-Bili-Review-Key", "value": secret}}], ensure_ascii=False))
PY
for f in bili_review_submit bili_review_status; do
  dc exec -T n8n sh -c "cat > /tmp/$f.json; n8n import:workflow --input=/tmp/$f.json; r=\$?; rm -f /tmp/$f.json; exit \$r" < "n8n/$f.json" | tail -1
done
for id in biliReviewSubmt1 biliReviewStats1; do dc exec -T n8n n8n publish:workflow --id="$id" | tail -1; done
echo "n8n 재시작(웹훅 등록)"; dc restart n8n >/dev/null 2>&1
for _ in $(seq 1 40); do curl -sf -o /dev/null http://localhost:5678/healthz && { echo "n8n 준비됨"; exit 0; }; sleep 2; done
echo "n8n 이 준비되지 않았습니다"; exit 1
