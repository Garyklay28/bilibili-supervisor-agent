"""n8n 워크플로 JSON 두 개를 만든다 (사람 승인 에이전트용). 비밀값은 들어가지 않는다 — 자격 증명은 ID 로만 참조.

  submit : POST /webhook/bili-review         → 대기 행 저장 → 양식 주소 응답 → 사람이 양식을 낼 때까지 대기 → 결과 저장
  status : GET  /webhook/bili-review-status  → 저장된 결과 응답 (파이썬이 폴링)
결과는 n8n Data Table(bili_reviews)에 둔다. 두 웹훅 모두 Header Auth 가 필요하다.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = "bili_reviews"
CRED = {"httpHeaderAuth": {"id": "biliReviewAuth01", "name": "B站人工审批密钥"}}
COLUMNS = ["review_id", "run_id", "stage", "digest", "status", "decision", "comment", "reviewer", "decided_at"]
TABLE_REF = {"__rl": True, "mode": "name", "value": TABLE}
BODY = "$('接收审批请求').first().json.body"
WAIT_HOURS = 72
MAX_CHOICES = 6  # 주제 5개 + '都不选'


def node(name, type_, ver, x, params, y=0, **extra):
    return dict({"id": name, "name": name, "type": "n8n-nodes-base." + type_,
                 "typeVersion": ver, "position": [x, y], "parameters": params}, **extra)


def ensure_table(name, x, y=0):
    return node(name, "dataTable", 1.1, x, {
        "resource": "table", "operation": "create", "tableName": TABLE,
        "columns": {"column": [{"name": c, "type": "string"} for c in COLUMNS]},
        "options": {"createIfNotExists": True}}, y)


def row(name, x, operation, values, y=0):
    p = {"resource": "row", "operation": operation, "dataTableId": TABLE_REF,
         "columns": {"mappingMode": "defineBelow", "value": values, "matchingColumns": [],
                     "schema": [{"id": c, "displayName": c, "type": "string", "required": False, "defaultMatch": False,
                                 "display": True, "canBeUsedToMatch": True} for c in COLUMNS]}, "options": {}}
    if operation == "update":
        p.update(matchType="allConditions", filters={"conditions": [
            {"keyName": "review_id", "condition": "eq", "keyValue": "={{ %s.review_id }}" % BODY}]})
    return node(name, "dataTable", 1.1, x, p, y)


def wait_form(n, y):
    """선택지가 n 개인 승인 양식. n8n 양식은 선택지 '개수'를 식으로 정할 수 없어 개수마다 하나씩 둔다(1~6)."""
    return node("等待人工审批（%d 个选项）" % n, "wait", 1.2, 1100, {
        "resume": "form", "incomingAuthentication": "none", "formTitle": "={{ %s.title }}" % BODY,
        "formDescription": "B站模块 · 人工审批",
        "formFields": {"values": [
            {"fieldType": "html", "elementName": "content", "html": "={{ %s.html }}" % BODY},
            {"fieldLabel": "决定", "fieldType": "radio", "requiredField": True,
             "fieldOptions": {"values": [{"option": "={{ %s.choices[%d] }}" % (BODY, i)} for i in range(n)]}},
            {"fieldLabel": "意见", "fieldType": "textarea", "placeholder": "打回时必填：写清楚要改什么"},
            {"fieldLabel": "审批人", "fieldType": "text", "requiredField": True, "placeholder": "你的名字"}]},
        "responseMode": "onReceived", "limitWaitTime": True, "limitType": "afterTimeInterval",
        "resumeAmount": WAIT_HOURS, "resumeUnit": "hours",
        "options": {"appendAttribution": False, "respondWithOptions": {"values": {
            "respondWith": "text", "formSubmittedText": "已记录你的审批结果，可以关闭此页面。"}}}},
        y, webhookId="b1e2f3a4-0002-4a6b-9c01-b11b110e1%03d" % n)


def chain(nodes):
    return {a["name"]: {"main": [[{"node": b["name"], "type": "main", "index": 0}]]} for a, b in zip(nodes, nodes[1:])}


def workflow(wid, name, nodes):
    return {"id": wid, "name": name, "nodes": nodes, "connections": chain(nodes), "active": False,
            "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "all"}, "pinData": {}}


SUBMIT = workflow("biliReviewSubmt1", "B站人工审批 · 提交与等待", [
    node("接收审批请求", "webhook", 2.2, 0, {"httpMethod": "POST", "path": "bili-review", "authentication": "headerAuth",
                                       "responseMode": "responseNode", "options": {}},
         webhookId="b1e2f3a4-0001-4a6b-9c01-b11b110e0001", credentials=CRED),
    ensure_table("确保结果表存在", 220),
    row("登记待审批", 440, "insert", {
        "review_id": "={{ %s.review_id }}" % BODY, "run_id": "={{ %s.run_id }}" % BODY, "stage": "={{ %s.stage }}" % BODY,
        "digest": "={{ %s.digest }}" % BODY, "status": "pending", "decision": "", "comment": "", "reviewer": "", "decided_at": ""}),
    node("返回表单地址", "respondToWebhook", 1.5, 660, {
        "respondWith": "json", "options": {},
        "responseBody": "={{ JSON.stringify({ review_id: %s.review_id, form_url: $execution.resumeFormUrl }) }}" % BODY}),
    row("保存审批结果", 1340, "update", {
        # 시간 초과면 양식 값이 없다 → expired
        "status": "={{ $json['决定'] ? 'decided' : 'expired' }}", "decision": "={{ $json['决定'] || '' }}",
        "comment": "={{ $json['意见'] || '' }}", "reviewer": "={{ $json['审批人'] || '' }}", "decided_at": "={{ $now.toISO() }}"}),
])

# 응답 뒤에 선택지 개수별 양식으로 나눈 다음 결과 저장에서 합친다
_switch = node("按选项个数分流", "switch", 3.2, 880, {
    "mode": "expression", "numberOutputs": MAX_CHOICES, "output": "={{ %s.choices.length - 1 }}" % BODY})
_waits = [wait_form(n, (n - 3) * 180) for n in range(1, MAX_CHOICES + 1)]
_link = lambda name: {"node": name, "type": "main", "index": 0}  # noqa: E731
SUBMIT["nodes"] += [_switch] + _waits
SUBMIT["connections"].update({
    "返回表单地址": {"main": [[_link(_switch["name"])]]},
    _switch["name"]: {"main": [[_link(w["name"])] for w in _waits]},
    **{w["name"]: {"main": [[_link("保存审批结果")]]} for w in _waits}})

STATUS = workflow("biliReviewStats1", "B站人工审批 · 查询结果", [
    node("查询请求", "webhook", 2.2, 0, {"httpMethod": "GET", "path": "bili-review-status", "authentication": "headerAuth",
                                     "responseMode": "responseNode", "options": {}},
         webhookId="b1e2f3a4-0003-4a6b-9c01-b11b110e0003", credentials=CRED),
    ensure_table("确保结果表存在", 220),
    node("读取结果", "dataTable", 1.1, 440, {
        "resource": "row", "operation": "get", "dataTableId": TABLE_REF, "matchType": "allConditions", "returnAll": False, "limit": 1,
        "filters": {"conditions": [{"keyName": "review_id", "condition": "eq",
                                    "keyValue": "={{ $('查询请求').first().json.query.review_id || '-' }}"}]}},
         alwaysOutputData=True),
    node("返回结果", "respondToWebhook", 1.5, 660, {
        "respondWith": "json", "options": {},
        "responseBody": "={{ JSON.stringify($json.review_id ? { review_id: $json.review_id, stage: $json.stage, digest: $json.digest, "
                        "status: $json.status, decision: $json.decision, comment: $json.comment, reviewer: $json.reviewer, "
                        "decided_at: $json.decided_at } : { status: 'not_found' }) }}"}),
])

STATUS["settings"]["saveDataSuccessExecution"] = "none"  # 조회 기록은 남기지 않는다 (승인 기록은 submit 쪽에 남음)

if __name__ == "__main__":
    for fname, wf in (("bili_review_submit.json", SUBMIT), ("bili_review_status.json", STATUS)):
        (HERE / fname).write_text(json.dumps(wf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("저장:", fname)
