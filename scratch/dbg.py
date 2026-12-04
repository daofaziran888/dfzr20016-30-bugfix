import os, tempfile
os.environ["WORKBENCH_DB"] = tempfile.mktemp(suffix=".sqlite3")
import sys
sys.path.insert(0, "/workspace/backend")
from app.store import store
from app.services.inquiry import InquiryService
from app.services.intent_predict import IntentPredictService

with store.edit("category"):
    store.rows("category").append({"id": 50, "类别名称": "播放体验", "关键词集": "播放,视频,卡顿,缓冲",
        "优先级": "1", "启用状态": "已启用", "登记编号": "C50", "负责人": "t",
        "生效版本": "v1", "备注说明": "", "status": "已确认", "pending": False, "abnormal": False})
with store.edit("keyword_lib"):
    store.rows("keyword_lib").append({"id": 50, "关键词": "视频播放卡顿", "所属类别": "播放体验",
        "匹配权重": "1.0", "添加日期": "2026-12-01", "登记编号": "K50", "负责人": "t",
        "生效版本": "v1", "备注说明": "", "status": "已确认", "pending": False, "abnormal": False})
res = IntentPredictService().predict_intent("视频播放一直卡顿怎么办")
import json
print(json.dumps(res, ensure_ascii=False, indent=1))
