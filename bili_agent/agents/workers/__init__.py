"""빌리빌리 에이전트 6개 (기획안 12장 「에이전트 6개 구조도」) + 7 사람 승인 + 8 영상 해부.

| # | 에이전트 | 파일 | LLM | DB(13장) |
|---|---|---|---|---|
| 1 | collector   | w1_collector.py   | O (출처 판단) | raw_snapshots |
| 2 | normalizer  | w2_normalizer.py  | O (별칭 후보) | videos, game_aliases |
| 3 | scorer      | w3_scorer.py      | X (코드만)    | topic_scores |
| 4 | analyst     | w4_analyst.py     | O             | analyses |
| 5 | planner     | w5_planner.py     | O (작성+검토) | plans |
| 6 | performance | w6_performance.py | O             | uploads, performance, score_weights |
| 7 | human_review | w7_human_review.py | X (사람이 n8n 양식으로 답함) | — |
| 8 | dissector   | w8_dissector.py   | O (해부+手册) | — (고른 게임만, Aside 실시간) |
"""
from . import w1_collector, w2_normalizer, w3_scorer, w4_analyst, w5_planner, w6_performance, w7_human_review, w8_dissector

WORKERS = {m.SPEC.name: m.SPEC for m in (w1_collector, w2_normalizer, w3_scorer, w4_analyst, w5_planner, w6_performance,
                                         w7_human_review, w8_dissector)}
