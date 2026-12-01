import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


SIX_ASPECTS = (
    "Location",
    "Morphology",
    "Composition",
    "Crystallinity",
    "Distribution",
    "Interface",
)

HIGH_RISK_ARTIFACTS = {
    "ROI_MISS",
    "LAMMELA_THICKNESS",
    "FIB_DAMAGE",
    "BEAM_DAMAGE",
    "OVERLAP_OR_LIMIT",
}

VERDICT_SCORE_MAP = {
    "MATCH": 1.0,
    "PARTIAL": 0.5,
    "MISMATCH": -1.0,
    "UNVERIFIABLE": 0.0,
}

MISMATCH_GUIDANCE = {
    "SAMPLE_LIMIT": (
        "LEVEL_1_TEM_SAMPLE",
        "시편 ROI/두께/FIB·빔 손상/검출한계를 점검하고 UNVERIFIABLE을 Mismatch로 오판하지 않도록 재확인",
    ),
    "LOCATION": (
        "LEVEL_2_FE_MEASUREMENT",
        "앞단 Localization 좌표·오프셋과 TEM 시편 위치 정합을 재검토",
    ),
    "MORPHOLOGY": (
        "LEVEL_4_PHYSICS_MODEL",
        "실측 형상/구조를 기반으로 기존 물리 모델 수정 또는 신규 가설을 생성",
    ),
    "COMPOSITION": (
        "LEVEL_1_TEM_SAMPLE",
        "EDS/EELS 검출한계·피크 중첩·박편 두께 및 계면 조성/산화 조건을 점검",
    ),
    "DISTRIBUTION": (
        "LEVEL_1_TEM_SAMPLE",
        "정상부 vs 불량부 비교 시편 및 공간적 샘플링 대표성/국부성을 점검",
    ),
    "SCALE": (
        "LEVEL_2_FE_MEASUREMENT",
        "앞단 신호 기반 결함 크기 추정과 실측 결함 스케일 간 차이를 재검토",
    ),
    "CAUSAL": (
        "LEVEL_3_FE_INTERPRETATION",
        "앞단 전기적 해석 전제와 실제 결함의 소자 동작/성능 인과 연결을 재검토",
    ),
}

DEFAULT_NBA_ACTIONS: List[Dict[str, Any]] = [
    {
        "action_id": "STEM_DIFF_PAIR",
        "title": "정상부 vs 불량부 동일 영역 STEM(HAADF/BF) 비교",
        "target_aspects": ["Location", "Morphology", "Distribution", "Interface"],
        "cost": 1.0,
        "resolves": "구조·층·계면 변화가 불량 위치에 특이적인지(분포/국부성) 판별",
    },
    {
        "action_id": "EDS_COMPOSITION_MAP",
        "title": "계면/경계 영역 STEM-EDS 원소 맵 및 라인 프로파일",
        "target_aspects": ["Composition", "Interface"],
        "cost": 1.2,
        "resolves": "원소 농도 구배·확산·오염 및 조성 불일치 여부 판별",
    },
    {
        "action_id": "EELS_CHEMICAL_STATE",
        "title": "EELS(Core-loss / Low-loss) 화학 결합·산화 상태 분석",
        "target_aspects": ["Composition", "Interface"],
        "cost": 1.6,
        "resolves": "산화/반응층의 화학적 상태 및 경원소 거동 판별",
    },
    {
        "action_id": "HRTEM_LATTICE_CHECK",
        "title": "HRTEM / FFT 격자 주기성 및 상(Phase) 확인",
        "target_aspects": ["Crystallinity", "Morphology"],
        "cost": 1.5,
        "resolves": "비정질화·상 변태·국부 격자 왜곡 여부 판별",
    },
    {
        "action_id": "LAMELLA_THINNING_RECHECK",
        "title": "박편 두께 재박막화 또는 저손상 최종 폴리싱 후 재관측",
        "target_aspects": ["Composition", "Interface", "Morphology"],
        "cost": 1.7,
        "resolves": "두께/중첩/FIB 손상으로 발생한 UNVERIFIABLE 관측 해소",
    },
    {
        "action_id": "ROI_RETARGET_AND_CUT",
        "title": "앞단 좌표/오프셋 재정합 후 타겟 ROI 추가 단면 채취",
        "target_aspects": ["Location", "Distribution", "Morphology"],
        "cost": 1.9,
        "resolves": "ROI 오프셋 또는 국부성으로 놓친 결함 위치 재확인",
    },
]

SCHEMA_SQL_V3 = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    device_arch TEXT NOT NULL,
    circuit_block TEXT NOT NULL,
    domain_module TEXT NOT NULL,
    target_region TEXT,
    electrical_summary TEXT,
    process_context TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_items (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    tag TEXT NOT NULL,
    detail TEXT NOT NULL,
    epistemic_level TEXT NOT NULL,
    is_independent INTEGER NOT NULL DEFAULT 1,
    params_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS hypothesis_rules (
    rule_id TEXT PRIMARY KEY,
    arch_scope TEXT NOT NULL DEFAULT '*',
    circuit_scope TEXT NOT NULL DEFAULT '*',
    domain_scope TEXT NOT NULL DEFAULT '*',
    required_tags_json TEXT NOT NULL,
    any_tags_json TEXT NOT NULL,
    param_conditions_json TEXT NOT NULL DEFAULT '[]',
    parent_rule_id TEXT,
    hypothesis_code TEXT NOT NULL,
    hypothesis_title TEXT NOT NULL,
    mechanism_summary TEXT NOT NULL,
    base_confidence REAL NOT NULL DEFAULT 0.5,
    predictions_json TEXT NOT NULL,
    discriminators_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hypotheses (
    hypothesis_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    parent_hypothesis_id INTEGER,
    rule_id TEXT,
    code TEXT NOT NULL,
    title TEXT NOT NULL,
    mechanism_summary TEXT NOT NULL,
    confidence REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    matched_params_json TEXT NOT NULL DEFAULT '[]',
    predictions_json TEXT NOT NULL,
    discriminators_json TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases(case_id),
    FOREIGN KEY (parent_hypothesis_id) REFERENCES hypotheses(hypothesis_id)
);

CREATE TABLE IF NOT EXISTS tem_observations (
    obs_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    technique TEXT NOT NULL,
    target_location TEXT NOT NULL,
    aspect TEXT NOT NULL,
    observed_value TEXT NOT NULL,
    verifiable_flag INTEGER NOT NULL DEFAULT 1,
    artifact_risk TEXT NOT NULL DEFAULT 'NONE',
    artifact_note TEXT,
    tem_params_json TEXT NOT NULL DEFAULT '{}',
    raw_ref TEXT,
    FOREIGN KEY (case_id) REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS validations (
    validation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    hypothesis_id INTEGER NOT NULL,
    obs_id INTEGER,
    aspect TEXT NOT NULL,
    positive_prediction TEXT NOT NULL,
    negative_prediction TEXT NOT NULL,
    observed_value TEXT,
    verdict TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    score_contrib REAL NOT NULL DEFAULT 0.0,
    rationale TEXT,
    FOREIGN KEY (case_id) REFERENCES cases(case_id),
    FOREIGN KEY (hypothesis_id) REFERENCES hypotheses(hypothesis_id),
    FOREIGN KEY (obs_id) REFERENCES tem_observations(obs_id)
);

CREATE TABLE IF NOT EXISTS backtracks (
    backtrack_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    hypothesis_id INTEGER,
    mismatch_type TEXT NOT NULL,
    backtrack_level TEXT NOT NULL,
    invalidated_premise TEXT NOT NULL,
    root_cause_of_error TEXT NOT NULL,
    next_action TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES cases(case_id),
    FOREIGN KEY (hypothesis_id) REFERENCES hypotheses(hypothesis_id)
);

CREATE TABLE IF NOT EXISTS causal_models (
    model_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    based_on_hypothesis_id INTEGER,
    model_version TEXT NOT NULL,
    parent_model_id INTEGER,
    physical_defect TEXT NOT NULL,
    material_change TEXT NOT NULL,
    device_effect TEXT NOT NULL,
    electrical_impact TEXT NOT NULL,
    evidence_maturity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    notes TEXT,
    FOREIGN KEY (case_id) REFERENCES cases(case_id),
    FOREIGN KEY (based_on_hypothesis_id) REFERENCES hypotheses(hypothesis_id)
);
"""


def normalize_predictions(raw_preds: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_aspect = {p["aspect"]: p for p in raw_preds}
    normalized: List[Dict[str, Any]] = []
    for aspect in SIX_ASPECTS:
        item = by_aspect.get(aspect, {})
        normalized.append(
            {
                "aspect": aspect,
                "positive_prediction": item.get(
                    "positive_prediction",
                    item.get("expected", "해당 항목에서 특이 변화 미지정"),
                ),
                "negative_prediction": item.get(
                    "negative_prediction",
                    "기대 변화가 나타나지 않으면 해당 항목의 가설 지지력이 약화됨",
                ),
                "weight": float(item.get("weight", 1.0)),
            }
        )
    return normalized


def _eval_condition(actual: Any, op: str, expected: Any) -> bool:
    if actual is None:
        return False
    op_norm = op.lower()
    try:
        if op_norm == "gt":
            return float(actual) > float(expected)
        if op_norm == "gte":
            return float(actual) >= float(expected)
        if op_norm == "lt":
            return float(actual) < float(expected)
        if op_norm == "lte":
            return float(actual) <= float(expected)
        if op_norm == "eq":
            return actual == expected
        if op_norm == "contains":
            return str(expected).lower() in str(actual).lower()
        if op_norm == "in":
            return actual in expected
    except (ValueError, TypeError):
        return False
    return False


@dataclass
class PFALoopEngineV3:
    db_path: str = "pfa_loop_v3.db"

    def __post_init__(self) -> None:
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL_V3)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def create_case(
        self,
        case_id: str,
        title: str,
        device_arch: str = "GAA",
        circuit_block: str = "LOGIC",
        domain_module: str = "GENERAL",
        target_region: str = "",
        electrical_summary: str = "",
        process_context: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO cases (
                case_id, title, device_arch, circuit_block, domain_module,
                target_region, electrical_summary, process_context, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                title,
                device_arch.upper(),
                circuit_block.upper(),
                domain_module.upper(),
                target_region,
                electrical_summary,
                process_context,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    def add_evidence(
        self,
        case_id: str,
        source_type: str,
        tag: str,
        detail: str,
        epistemic_level: str = "OBSERVED_FACT",
        is_independent: bool = True,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO evidence_items (
                case_id, source_type, tag, detail, epistemic_level, is_independent, params_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                source_type.upper(),
                tag.upper(),
                detail,
                epistemic_level.upper(),
                1 if is_independent else 0,
                json.dumps(params or {}, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def upsert_rule(self, rule: Dict[str, Any]) -> None:
        preds = normalize_predictions(rule.get("predictions", []))
        self.conn.execute(
            """
            INSERT INTO hypothesis_rules (
                rule_id, arch_scope, circuit_scope, domain_scope,
                required_tags_json, any_tags_json, param_conditions_json,
                parent_rule_id, hypothesis_code, hypothesis_title,
                mechanism_summary, base_confidence, predictions_json, discriminators_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                arch_scope=excluded.arch_scope,
                circuit_scope=excluded.circuit_scope,
                domain_scope=excluded.domain_scope,
                required_tags_json=excluded.required_tags_json,
                any_tags_json=excluded.any_tags_json,
                param_conditions_json=excluded.param_conditions_json,
                parent_rule_id=excluded.parent_rule_id,
                hypothesis_code=excluded.hypothesis_code,
                hypothesis_title=excluded.hypothesis_title,
                mechanism_summary=excluded.mechanism_summary,
                base_confidence=excluded.base_confidence,
                predictions_json=excluded.predictions_json,
                discriminators_json=excluded.discriminators_json
            """,
            (
                rule["rule_id"],
                rule.get("arch_scope", "*").upper(),
                rule.get("circuit_scope", "*").upper(),
                rule.get("domain_scope", "*").upper(),
                json.dumps([t.upper() for t in rule.get("required_tags", [])], ensure_ascii=False),
                json.dumps([t.upper() for t in rule.get("any_tags", [])], ensure_ascii=False),
                json.dumps(rule.get("param_conditions", []), ensure_ascii=False),
                rule.get("parent_rule_id"),
                rule["hypothesis_code"],
                rule["hypothesis_title"],
                rule["mechanism_summary"],
                float(rule.get("base_confidence", 0.5)),
                json.dumps(preds, ensure_ascii=False),
                json.dumps(rule.get("discriminators", []), ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def load_kb_from_file(self, json_path: str) -> List[Dict[str, Any]]:
        if not os.path.exists(json_path):
            return DEFAULT_NBA_ACTIONS
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        rules = data.get("rules", data) if isinstance(data, dict) else data
        for r in rules:
            self.upsert_rule(r)
        if isinstance(data, dict) and data.get("nba_actions"):
            return list(data["nba_actions"])
        return DEFAULT_NBA_ACTIONS

    def generate_hypotheses(self, case_id: str, regenerate: bool = False) -> List[Dict[str, Any]]:
        if regenerate:
            self.conn.execute("DELETE FROM validations WHERE case_id = ?", (case_id,))
            self.conn.execute("DELETE FROM hypotheses WHERE case_id = ?", (case_id,))
            self.conn.commit()

        existing = self.conn.execute(
            "SELECT * FROM hypotheses WHERE case_id = ? ORDER BY confidence DESC, hypothesis_id ASC",
            (case_id,),
        ).fetchall()
        if existing and not regenerate:
            return [
                {
                    "hypothesis_id": r["hypothesis_id"],
                    "code": r["code"],
                    "title": r["title"],
                    "confidence": r["confidence"],
                    "status": r["status"],
                    "matched_params": json.loads(r["matched_params_json"]),
                    "predictions": json.loads(r["predictions_json"]),
                    "discriminators": json.loads(r["discriminators_json"]),
                }
                for r in existing
            ]

        case_row = self.conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
        if not case_row:
            raise ValueError(f"Unknown case_id: {case_id}")

        ev_rows = self.conn.execute("SELECT * FROM evidence_items WHERE case_id = ?", (case_id,)).fetchall()
        observed_tags = {r["tag"].upper() for r in ev_rows}
        # 단서가 1개 이상 등록된 경우 기본 이상 신호(ANOMALY_SIG)를 자동 보완하여 단일 태그 입력 시에도 가설 분기가 동작하도록 함
        if observed_tags:
            observed_tags.add("ANOMALY_SIG")
        indep_count = sum(1 for r in ev_rows if r["is_independent"] == 1)
        param_pool = [{"source_type": r["source_type"], "params": json.loads(r["params_json"] or "{}")} for r in ev_rows]

        rules = self.conn.execute("SELECT * FROM hypothesis_rules").fetchall()
        ordered_rules = sorted(rules, key=lambda r: (1 if r["parent_rule_id"] else 0, r["rule_id"]))
        rule_to_hyp_id: Dict[str, int] = {}
        created: List[Dict[str, Any]] = []

        def _match_rules(strict_params: bool, strict_any: bool) -> List[tuple]:
            matched_list = []
            for r in ordered_rules:
                if r["arch_scope"] not in ("*", case_row["device_arch"]):
                    continue
                if r["circuit_scope"] not in ("*", case_row["circuit_block"]):
                    continue
                if r["domain_scope"] not in ("*", case_row["domain_module"]):
                    continue

                req_tags = set(json.loads(r["required_tags_json"]))
                any_tags = set(json.loads(r["any_tags_json"]))
                if observed_tags and not req_tags.issubset(observed_tags):
                    continue
                if strict_any and any_tags and not (any_tags & observed_tags):
                    continue

                conds = json.loads(r["param_conditions_json"] or "[]")
                matched_cond_desc: List[str] = []
                all_conds_ok = True
                if strict_params:
                    for cond in conds:
                        src_filter = cond.get("source_type", "*").upper()
                        key = cond["key"]
                        op = cond["op"]
                        target_val = cond["value"]
                        cond_hit = False
                        for entry in param_pool:
                            if src_filter != "*" and entry["source_type"] != src_filter:
                                continue
                            if key in entry["params"] and _eval_condition(entry["params"][key], op, target_val):
                                cond_hit = True
                                matched_cond_desc.append(f"{key} {op} {target_val} (실측={entry['params'][key]})")
                                break
                        if not cond_hit:
                            all_conds_ok = False
                            break
                elif conds:
                    matched_cond_desc.append("정량 파라미터 미입력/완화 매칭으로 후보 포함")
                if not all_conds_ok:
                    continue
                matched_list.append((r, any_tags, matched_cond_desc))
            return matched_list

        candidates = _match_rules(strict_params=True, strict_any=True)
        if not candidates:
            candidates = _match_rules(strict_params=False, strict_any=True)
        if not candidates:
            candidates = _match_rules(strict_params=False, strict_any=False)

        for r, any_tags, matched_cond_desc in candidates:

            matched_any = len(any_tags & observed_tags)
            conf = round(
                min(
                    0.95,
                    max(
                        0.05,
                        r["base_confidence"]
                        + 0.05 * matched_any
                        + 0.04 * len(matched_cond_desc)
                        + 0.02 * max(0, indep_count - 1),
                    ),
                ),
                3,
            )
            parent_hyp_id = rule_to_hyp_id.get(r["parent_rule_id"]) if r["parent_rule_id"] else None
            preds = normalize_predictions(json.loads(r["predictions_json"]))

            cur = self.conn.execute(
                """
                INSERT INTO hypotheses (
                    case_id, parent_hypothesis_id, rule_id, code, title,
                    mechanism_summary, confidence, status, matched_params_json,
                    predictions_json, discriminators_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                """,
                (
                    case_id,
                    parent_hyp_id,
                    r["rule_id"],
                    r["hypothesis_code"],
                    r["hypothesis_title"],
                    r["mechanism_summary"],
                    conf,
                    json.dumps(matched_cond_desc, ensure_ascii=False),
                    json.dumps(preds, ensure_ascii=False),
                    r["discriminators_json"],
                ),
            )
            hyp_id = int(cur.lastrowid)
            rule_to_hyp_id[r["rule_id"]] = hyp_id
            created.append(
                {
                    "hypothesis_id": hyp_id,
                    "code": r["hypothesis_code"],
                    "title": r["hypothesis_title"],
                    "confidence": conf,
                    "status": "ACTIVE",
                    "matched_params": matched_cond_desc,
                    "predictions": preds,
                    "discriminators": json.loads(r["discriminators_json"]),
                }
            )

        self.conn.commit()
        created.sort(key=lambda x: x["confidence"], reverse=True)
        return created

    def add_tem_observation(
        self,
        case_id: str,
        technique: str,
        target_location: str,
        aspect: str,
        observed_value: str,
        verifiable_flag: bool = True,
        artifact_risk: str = "NONE",
        artifact_note: str = "",
        tem_params: Optional[Dict[str, Any]] = None,
        raw_ref: str = "",
    ) -> int:
        if aspect not in SIX_ASPECTS:
            raise ValueError(f"Aspect must be one of {SIX_ASPECTS}")
        params = dict(tem_params or {})
        risk = artifact_risk.upper()
        notes: List[str] = [artifact_note] if artifact_note else []

        lam_nm = params.get("lamella_thickness_nm")
        roi_offset_nm = params.get("roi_offset_nm")
        drift_nm = params.get("drift_nm")

        if lam_nm is not None and float(lam_nm) > 120.0 and risk == "NONE":
            risk = "LAMMELA_THICKNESS"
            notes.append(f"박편 두께 {lam_nm} nm > 120 nm 기준 초과")
        if roi_offset_nm is not None and float(roi_offset_nm) > 50.0 and risk == "NONE":
            risk = "ROI_MISS"
            notes.append(f"ROI 오프셋 {roi_offset_nm} nm > 50 nm 기준 초과")
        if drift_nm is not None and float(drift_nm) > 15.0 and risk == "NONE":
            risk = "OVERLAP_OR_LIMIT"
            notes.append(f"드리프트 {drift_nm} nm > 15 nm 기준 초과")

        is_verifiable = bool(verifiable_flag) and (risk not in HIGH_RISK_ARTIFACTS)
        cur = self.conn.execute(
            """
            INSERT INTO tem_observations (
                case_id, technique, target_location, aspect, observed_value,
                verifiable_flag, artifact_risk, artifact_note, tem_params_json, raw_ref
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                technique.upper(),
                target_location,
                aspect,
                observed_value,
                1 if is_verifiable else 0,
                risk,
                " | ".join(notes),
                json.dumps(params, ensure_ascii=False),
                raw_ref,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def evaluate_aspect_with_gate(
        self,
        case_id: str,
        hypothesis_id: int,
        aspect: str,
        requested_verdict: str,
        obs_id: Optional[int] = None,
        observed_value: Optional[str] = None,
        rationale: str = "",
    ) -> Dict[str, Any]:
        hyp = self.conn.execute("SELECT * FROM hypotheses WHERE hypothesis_id = ?", (hypothesis_id,)).fetchone()
        if not hyp:
            raise ValueError(f"Unknown hypothesis_id: {hypothesis_id}")

        preds = {p["aspect"]: p for p in json.loads(hyp["predictions_json"])}
        p_info = preds.get(
            aspect,
            {"aspect": aspect, "positive_prediction": "미지정", "negative_prediction": "미지정", "weight": 1.0},
        )
        obs_row = None
        if obs_id is not None:
            obs_row = self.conn.execute("SELECT * FROM tem_observations WHERE obs_id = ?", (obs_id,)).fetchone()

        gate_reason = ""
        verdict = requested_verdict.upper()
        if obs_row is not None and (obs_row["verifiable_flag"] == 0 or obs_row["artifact_risk"] in HIGH_RISK_ARTIFACTS):
            verdict = "UNVERIFIABLE"
            gate_reason = f"TEM 조건/아티팩트 제한({obs_row['artifact_risk']}): {obs_row['artifact_note']}"

        if verdict not in VERDICT_SCORE_MAP:
            raise ValueError(f"Invalid verdict: {verdict}")

        weight = float(p_info["weight"])
        score_contrib = 0.0 if verdict == "UNVERIFIABLE" else round(weight * VERDICT_SCORE_MAP[verdict], 4)
        final_obs_val = observed_value if observed_value is not None else (obs_row["observed_value"] if obs_row else None)
        final_rationale = f"{rationale} | {gate_reason}".strip(" |") if gate_reason else rationale

        self.conn.execute(
            """
            INSERT INTO validations (
                case_id, hypothesis_id, obs_id, aspect, positive_prediction,
                negative_prediction, observed_value, verdict, weight, score_contrib, rationale
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                hypothesis_id,
                obs_id,
                aspect,
                p_info["positive_prediction"],
                p_info["negative_prediction"],
                final_obs_val,
                verdict,
                weight,
                score_contrib,
                final_rationale,
            ),
        )

        auto_bt = None
        if verdict == "UNVERIFIABLE":
            auto_bt = self.record_backtrack(
                case_id=case_id,
                hypothesis_id=hypothesis_id,
                mismatch_type="SAMPLE_LIMIT",
                invalidated_premise=f"[{aspect}] 항목을 현재 TEM 조건/시편으로 확정 검증 가능하다는 전제",
                root_cause_of_error=gate_reason or "TEM 관측 검증 불가 조건 발생",
            )

        self.conn.commit()
        return {"aspect": aspect, "verdict": verdict, "score_contrib": score_contrib, "auto_backtrack": auto_bt}

    def summarize_hypothesis(self, hypothesis_id: int) -> Dict[str, Any]:
        rows = self.conn.execute("SELECT * FROM validations WHERE hypothesis_id = ?", (hypothesis_id,)).fetchall()
        verifiable = [r for r in rows if r["verdict"] != "UNVERIFIABLE"]
        denom = sum(r["weight"] for r in verifiable)
        numer = sum(r["score_contrib"] for r in verifiable)
        s_h = round(numer / denom, 3) if denom > 0 else 0.0
        has_mismatch = any(r["verdict"] == "MISMATCH" for r in verifiable)

        if not verifiable:
            status = "UNRESOLVED"
        elif s_h >= 0.55 and not has_mismatch:
            status = "SUPPORTED"
        elif s_h < 0.0 and has_mismatch:
            status = "REJECTED"
        else:
            status = "ACTIVE"

        self.conn.execute("UPDATE hypotheses SET status = ? WHERE hypothesis_id = ?", (status, hypothesis_id))
        self.conn.commit()
        return {
            "hypothesis_id": hypothesis_id,
            "s_h_score": s_h,
            "verifiable_count": len(verifiable),
            "unverifiable_count": len(rows) - len(verifiable),
            "status": status,
        }

    def record_backtrack(
        self,
        case_id: str,
        hypothesis_id: Optional[int],
        mismatch_type: str,
        invalidated_premise: str,
        root_cause_of_error: str,
        custom_next_action: Optional[str] = None,
    ) -> Dict[str, str]:
        m_type = mismatch_type.upper()
        level, default_action = MISMATCH_GUIDANCE.get(
            m_type,
            ("LEVEL_3_FE_INTERPRETATION", "앞단 해석과 TEM/시편 조건 재검토"),
        )
        action = custom_next_action or default_action
        self.conn.execute(
            """
            INSERT INTO backtracks (
                case_id, hypothesis_id, mismatch_type, backtrack_level,
                invalidated_premise, root_cause_of_error, next_action
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (case_id, hypothesis_id, m_type, level, invalidated_premise, root_cause_of_error, action),
        )
        self.conn.commit()
        return {"mismatch_type": m_type, "backtrack_level": level, "next_action": action}

    def register_causal_model(
        self,
        case_id: str,
        model_version: str,
        physical_defect: str,
        material_change: str,
        device_effect: str,
        electrical_impact: str,
        evidence_maturity: str = "MECHANISTICALLY_PLAUSIBLE",
        based_on_hypothesis_id: Optional[int] = None,
        supersede_model_id: Optional[int] = None,
        notes: str = "",
    ) -> int:
        if supersede_model_id is not None:
            self.conn.execute("UPDATE causal_models SET status = 'SUPERSEDED' WHERE model_id = ?", (supersede_model_id,))
        cur = self.conn.execute(
            """
            INSERT INTO causal_models (
                case_id, based_on_hypothesis_id, model_version, parent_model_id,
                physical_defect, material_change, device_effect, electrical_impact,
                evidence_maturity, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
            """,
            (
                case_id,
                based_on_hypothesis_id,
                model_version,
                supersede_model_id,
                physical_defect,
                material_change,
                device_effect,
                electrical_impact,
                evidence_maturity.upper(),
                notes,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)


def rank_nba(
    hypotheses: List[Dict[str, Any]],
    validations: List[Dict[str, Any]],
    catalog: List[Dict[str, Any]],
    top_k: int = 5,
) -> List[Dict[str, Any]]:
    unresolved = [h for h in hypotheses if h.get("status") in ("ACTIVE", "UNRESOLVED")] or hypotheses
    matched_set = {(v["hypothesis_id"], v["aspect"]) for v in validations if v.get("verdict") == "MATCH"}
    issue_set = {
        (v["hypothesis_id"], v["aspect"])
        for v in validations
        if v.get("verdict") in ("MISMATCH", "UNVERIFIABLE", "PARTIAL")
    }
    demand: Dict[str, float] = {}
    for h in unresolved:
        hid = h["hypothesis_id"]
        conf = float(h.get("confidence", 0.5))
        for p in h.get("predictions", []):
            asp = p["aspect"]
            w = float(p.get("weight", 1.0))
            if (hid, asp) not in matched_set:
                boost = 1.5 if (hid, asp) in issue_set else 1.0
                demand[asp] = demand.get(asp, 0.0) + (w * conf * boost)

    scored: List[Dict[str, Any]] = []
    for item in catalog:
        gain = sum(demand.get(a, 0.0) for a in item.get("target_aspects", []))
        cost = float(item.get("cost", 1.0)) or 1.0
        scored.append(
            {
                "action_id": item["action_id"],
                "title": item["title"],
                "expected_info_gain": round(gain, 3),
                "analysis_cost": cost,
                "priority_score": round(gain / cost, 3),
                "resolves": item.get("resolves", ""),
            }
        )
    scored.sort(key=lambda x: x["priority_score"], reverse=True)
    return scored[:top_k]


def export_reports_v3(conn: sqlite3.Connection, case_id: str, nba_list: List[Dict[str, Any]], out_dir: str) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    c = conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
    if not c:
        raise ValueError(f"Case not found: {case_id}")

    evs = [dict(r) for r in conn.execute("SELECT * FROM evidence_items WHERE case_id = ?", (case_id,)).fetchall()]
    hyps = [dict(r) for r in conn.execute("SELECT * FROM hypotheses WHERE case_id = ?", (case_id,)).fetchall()]
    obs = [dict(r) for r in conn.execute("SELECT * FROM tem_observations WHERE case_id = ?", (case_id,)).fetchall()]
    vals = [dict(r) for r in conn.execute("SELECT * FROM validations WHERE case_id = ?", (case_id,)).fetchall()]
    bts = [dict(r) for r in conn.execute("SELECT * FROM backtracks WHERE case_id = ?", (case_id,)).fetchall()]
    cms = [dict(r) for r in conn.execute("SELECT * FROM causal_models WHERE case_id = ?", (case_id,)).fetchall()]

    payload = {
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "case": dict(c),
        "evidence": evs,
        "hypotheses": hyps,
        "tem_observations": obs,
        "validations": vals,
        "backtracks": bts,
        "causal_models": cms,
        "next_best_analyses": nba_list,
    }

    json_path = os.path.join(out_dir, f"{case_id}_v3_report.json")
    md_path = os.path.join(out_dir, f"{case_id}_v3_report.md")

    with open(json_path, "w", encoding="utf-8") as fj:
        json.dump(payload, fj, ensure_ascii=False, indent=2)

    lines = [
        f"# PFA 폐루프 리포트(v3): {c['case_id']} — {c['title']}",
        f"- **Arch / Circuit / Module:** `{c['device_arch']}` / `{c['circuit_block']}` / `{c['domain_module']}`",
        f"- **Target Region:** `{c['target_region']}`",
        "",
        "## 1. 앞단 단서 및 파라미터",
    ]
    for e in evs:
        lines.append(f"- `[{e['source_type']}]` **{e['tag']}**: {e['detail']} | params=`{e['params_json']}`")

    lines.append("\n## 2. 분기 가설")
    for h in hyps:
        lines.append(f"- **({h['code']}) {h['title']}** — conf=`{h['confidence']}`, status=`{h['status']}`, matched_params=`{h['matched_params_json']}`")

    lines.append("\n## 3. TEM 검증 및 백트레킹")
    for v in vals:
        lines.append(f"- H_ID `{v['hypothesis_id']}` | **{v['aspect']}** → `{v['verdict']}` (score=`{v['score_contrib']}`) | obs=`{v['observed_value']}`")
    for b in bts:
        lines.append(f"- Backtrack `{b['backtrack_level']}` (`{b['mismatch_type']}`): {b['invalidated_premise']} → {b['next_action']}")

    lines.append("\n## 4. 4계층 인과 모델")
    for m in cms:
        lines.append(f"- **#{m['model_id']} {m['model_version']}** (`{m['status']}` / `{m['evidence_maturity']}`): {m['physical_defect']} → {m['material_change']} → {m['device_effect']} → {m['electrical_impact']}")

    lines.append("\n## 5. Next Best Analysis")
    for idx, n in enumerate(nba_list, start=1):
        lines.append(f"{idx}. **{n['title']}** (priority=`{n['priority_score']}`, gain=`{n['expected_info_gain']}`, cost=`{n['analysis_cost']}`) — {n['resolves']}")

    with open(md_path, "w", encoding="utf-8") as fm:
        fm.write("\n".join(lines) + "\n")

    return {"json_path": json_path, "md_path": md_path}


WIZARD_QSS = """
QMainWindow, QWidget#RootWidget {
    background-color: #ffffff;
    color: #1f2328;
    font-family: "Malgun Gothic", "Segoe UI", sans-serif;
}
QFrame#TopHeader {
    background-color: #f6f8fa;
    border-bottom: 1px solid #d0d7de;
}
QLabel#StepBadge {
    color: #1f6feb;
    font-size: 22px;
    font-weight: bold;
}
QLabel#StepGuide {
    color: #57606a;
    font-size: 13px;
}
QGroupBox {
    background-color: #ffffff;
    border: 1px solid #d0d7de;
    border-radius: 8px;
    margin-top: 12px;
    padding-top: 14px;
    font-weight: bold;
    color: #1f2328;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    border: 1px solid #afb8c1;
    border-radius: 6px;
    padding: 6px 8px;
    background-color: #ffffff;
    font-size: 13px;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 2px solid #1f6feb;
}
QPushButton {
    background-color: #f3f4f6;
    border: 1px solid #d0d7de;
    border-radius: 8px;
    padding: 8px 16px;
    font-size: 13px;
    font-weight: bold;
    color: #24292f;
}
QPushButton:hover {
    background-color: #e5e7eb;
}
QPushButton#PrimaryBtn {
    background-color: #1f6feb;
    border: none;
    color: #ffffff;
    font-size: 15px;
    padding: 10px 22px;
}
QPushButton#PrimaryBtn:hover {
    background-color: #1a5cc8;
}
QPushButton#SubActionBtn {
    background-color: #00bee0;
    border: none;
    color: #ffffff;
}
QPushButton#SubActionBtn:hover {
    background-color: #00a5c4;
}
QPushButton#SaveBlueBtn {
    background-color: #2e52a0;
    border: none;
    color: #ffffff;
}
QPushButton#SaveBlueBtn:hover {
    background-color: #23407d;
}
QTableWidget, QTreeWidget {
    border: 1px solid #d0d7de;
    border-radius: 6px;
    gridline-color: #eaeef2;
    font-size: 12px;
}
QHeaderView::section {
    background-color: #f6f8fa;
    border: none;
    border-bottom: 1px solid #d0d7de;
    padding: 6px;
    font-weight: bold;
}
"""


class PFAWizardWindow(QMainWindow):
    def __init__(self, db_path: str, kb_path: str, out_dir: str) -> None:
        super().__init__()
        self.setWindowTitle("PFA 역방향 피드백 폐루프 워크벤치 v3 (Step-by-Step 가이드)")
        self.resize(1160, 780)
        self.out_dir = out_dir
        self.engine = PFALoopEngineV3(db_path=db_path)
        self.nba_catalog = self.engine.load_kb_from_file(kb_path)
        self.active_case_id: Optional[str] = None
        self.current_step = 0

        self.setStyleSheet(WIZARD_QSS)
        self._build_ui()
        self._refresh_cases()
        self._go_step(0)

    def closeEvent(self, event: Any) -> None:
        self.engine.close()
        super().closeEvent(event)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("RootWidget")
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        # 상단 진행 바 (Step 1 ~ Step 6 표시 + 케이스 선택기)
        self.top_header = QFrame()
        self.top_header.setObjectName("TopHeader")
        th_lay = QHBoxLayout(self.top_header)
        th_lay.setContentsMargins(20, 12, 20, 12)

        self.step_pills: List[QPushButton] = []
        step_names = [
            "시작",
            "Step 1. 케이스",
            "Step 2. 앞단 단서",
            "Step 3. 가설/예측",
            "Step 4. TEM 검증",
            "Step 5. 인과/NBA",
            "Step 6. 완료",
        ]
        for idx, sname in enumerate(step_names):
            btn = QPushButton(sname)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _chk, i=idx: self._jump_step(i))
            th_lay.addWidget(btn)
            self.step_pills.append(btn)

        th_lay.addStretch()
        th_lay.addWidget(QLabel("활성 케이스:"))
        self.case_combo = QComboBox()
        self.case_combo.setMinimumWidth(240)
        self.case_combo.currentTextChanged.connect(self._on_case_changed)
        th_lay.addWidget(self.case_combo)
        main_lay.addWidget(self.top_header)

        # 중앙 스택 페이지 (Page 0 ~ Page 6)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_page0_welcome())
        self.stack.addWidget(self._build_page1_case())
        self.stack.addWidget(self._build_page2_evidence())
        self.stack.addWidget(self._build_page3_hypotheses())
        self.stack.addWidget(self._build_page4_validation())
        self.stack.addWidget(self._build_page5_causal_nba())
        self.stack.addWidget(self._build_page6_finish())
        main_lay.addWidget(self.stack, 1)

        # 하단 네비게이션 바 (이전 / 상태 안내 / 다음)
        self.nav_bar = QFrame()
        self.nav_bar.setObjectName("TopHeader")
        nb_lay = QHBoxLayout(self.nav_bar)
        nb_lay.setContentsMargins(24, 12, 24, 12)

        self.btn_prev = QPushButton("<- 이전 단계")
        self.btn_prev.clicked.connect(self._on_prev)
        nb_lay.addWidget(self.btn_prev)

        self.status_lbl = QLabel("안내: [시작하기]를 눌러 분석 케이스를 등록하세요.")
        self.status_lbl.setAlignment(Qt.AlignCenter)
        nb_lay.addWidget(self.status_lbl, 1)

        self.btn_next = QPushButton("다음 ->")
        self.btn_next.setObjectName("PrimaryBtn")
        self.btn_next.clicked.connect(self._on_next)
        nb_lay.addWidget(self.btn_next)

        main_lay.addWidget(self.nav_bar)
        self.setCentralWidget(root)

    def _step_header(self, step_title: str, guide_text: str) -> QVBoxLayout:
        box = QVBoxLayout()
        lbl_t = QLabel(step_title)
        lbl_t.setObjectName("StepBadge")
        lbl_g = QLabel(guide_text)
        lbl_g.setObjectName("StepGuide")
        lbl_g.setWordWrap(True)
        box.addWidget(lbl_t)
        box.addWidget(lbl_g)
        return box

    # Page 0: 성균관대 스타일 시작 페이지
    def _build_page0_welcome(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addStretch(2)

        title = QLabel("PFA 역방향 피드백 폐루프 워크벤치 v3")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-size: 36px; font-weight: bold; color: #1f2328;")
        lay.addWidget(title)

        sub = QLabel("FinFET / GAA · SRAM / Logic / DCIM — 가설 분기 · TEM 6항목 검증 · Mismatch 백트레킹")
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet("font-size: 16px; font-weight: bold; color: #57606a; margin-top: 8px;")
        lay.addWidget(sub)

        desc = QLabel(
            "Step 1부터 Step 6까지 순서대로 따라가며 앞단 단서(EFA/OFI/Nanoprobing)와\n"
            "TEM 관찰 결과를 연결하고, 인과 모델 및 리포트(MD/JSON)를 자동 생성합니다."
        )
        desc.setAlignment(Qt.AlignCenter)
        desc.setStyleSheet("font-size: 13px; color: #6e7781; margin-top: 16px;")
        lay.addWidget(desc)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        start_btn = QPushButton("▶  시작하기")
        start_btn.setObjectName("PrimaryBtn")
        start_btn.setMinimumSize(230, 56)
        start_btn.setStyleSheet("font-size: 22px; font-weight: bold; background-color: #1f6feb; color: white; border-radius: 10px;")
        start_btn.clicked.connect(lambda: self._go_step(1))
        btn_row.addWidget(start_btn)
        btn_row.addStretch()
        lay.addSpacing(30)
        lay.addLayout(btn_row)

        lay.addStretch(3)
        footer = QLabel("Foundry PFA Engineering Workflow  |  SQLite Local DB + Markdown/JSON Export")
        footer.setAlignment(Qt.AlignCenter)
        footer.setStyleSheet("color: #8c959f; font-size: 12px; padding-bottom: 16px;")
        lay.addWidget(footer)
        return w

    # Page 1: Step 1 케이스 생성 및 구조 선택
    def _build_page1_case(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(40, 24, 40, 20)
        lay.addLayout(
            self._step_header(
                "Step 1   분석 케이스 생성 및 소자 구조 선택",
                "분석할 웨이퍼/다이 케이스 ID와 소자 아키텍처(GAA/FinFET), 회로 블록(SRAM/Logic/DCIM), 공정 모듈을 입력하세요.",
            )
        )

        gb = QGroupBox("케이스 기본 정보")
        form = QFormLayout(gb)
        form.setSpacing(12)

        self.c_id = QLineEdit("GAA_CASE_001")
        self.c_id.setPlaceholderText("예: GAA_SRAM_W12_D04")
        self.c_title = QLineEdit("GAA 소자 전기적 이상 분석 케이스")
        self.c_arch = QComboBox()
        self.c_arch.addItems(["GAA", "FINFET", "HYBRID_OR_MULTI"])
        self.c_circuit = QComboBox()
        self.c_circuit.addItems(["SRAM", "LOGIC", "DCIM", "PERIPHERAL", "GENERAL"])
        self.c_domain = QComboBox()
        self.c_domain.addItems(["FEOL", "MOL", "BEOL", "GENERAL"])
        self.c_region = QLineEdit("Target_Node")
        self.c_elec = QLineEdit("")
        self.c_elec.setPlaceholderText("예: Ion 22% 감소, 대기 누설 1.8x 상승")
        self.c_proc = QLineEdit("")
        self.c_proc.setPlaceholderText("예: 채널 릴리즈 식각 조건 변경 Lot")

        form.addRow("Case ID *", self.c_id)
        form.addRow("케이스 제목 *", self.c_title)
        form.addRow("소자 구조 (Arch)", self.c_arch)
        form.addRow("회로 블록 (Circuit)", self.c_circuit)
        form.addRow("공정 모듈 (Module)", self.c_domain)
        form.addRow("타겟 영역 (Target Region)", self.c_region)
        form.addRow("전기적 이상 요약", self.c_elec)
        form.addRow("공정 이력 메모", self.c_proc)

        save_btn = QPushButton("케이스 저장 후 Step 2로 이동 ->")
        save_btn.setObjectName("SaveBlueBtn")
        save_btn.clicked.connect(self._on_save_case_and_next)
        form.addRow("", save_btn)

        lay.addWidget(gb)
        lay.addStretch()
        return w

    # Page 2: Step 2 앞단 단서 및 파라미터 입력
    def _build_page2_evidence(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(32, 20, 32, 16)
        lay.addLayout(
            self._step_header(
                "Step 2   앞단 분석 단서(EFA / OFI / Nanoprobing) 입력",
                "관찰된 전기적/광학적 단서 태그와 정량 파라미터(JSON)를 추가하세요. 태그 예: ANOMALY_SIG, ION_DROP, R_UP, LEAKAGE_UP, VTH_SHIFT, CELL_FAIL",
            )
        )

        body = QHBoxLayout()
        gb = QGroupBox("단서 추가 입력")
        ef = QFormLayout(gb)
        ef.setSpacing(10)

        self.e_src = QComboBox()
        self.e_src.addItems(["NANO_PROBING", "EFA", "OFI_OFA", "ELECTRICAL", "PROCESS", "OTHER"])

        self.e_tag = QComboBox()
        self.e_tag.setEditable(True)
        self.e_tag.addItems(["ANOMALY_SIG", "ION_DROP", "R_UP", "LEAKAGE_UP", "VTH_SHIFT", "CELL_FAIL", "CAP_OR_TIMING_SHIFT", "NO_HOTSPOT"])

        self.e_detail = QLineEdit("")
        self.e_detail.setPlaceholderText("예: 불량 셀 구동 전류 22% 하락 확인")
        self.e_epistemic = QComboBox()
        self.e_epistemic.addItems(["OBSERVED_FACT", "DERIVED_INTERPRETATION", "ENGINEER_ASSUMPTION"])
        self.e_indep = QCheckBox("독립 증거로 취급")
        self.e_indep.setChecked(True)
        self.e_params = QLineEdit('{"ion_drop_pct": 22.0, "r_ratio": 1.6}')

        btn_add = QPushButton("+ 단서 추가")
        btn_add.setObjectName("SubActionBtn")
        btn_add.clicked.connect(self._on_add_evidence)

        btn_preset = QPushButton("샘플 단서 자동 입력 (테스트용)")
        btn_preset.clicked.connect(self._on_add_sample_evidence)

        ef.addRow("출처 (Source)", self.e_src)
        ef.addRow("단서 태그 (Tag)", self.e_tag)
        ef.addRow("상세 설명", self.e_detail)
        ef.addRow("인식 수준", self.e_epistemic)
        ef.addRow("", self.e_indep)
        ef.addRow("파라미터 (JSON)", self.e_params)
        ef.addRow("", btn_add)
        ef.addRow("", btn_preset)
        body.addWidget(gb, 2)

        right = QVBoxLayout()
        right.addWidget(QLabel("현재 케이스에 등록된 앞단 단서 목록"))
        self.ev_tbl = QTableWidget(0, 5)
        self.ev_tbl.setHorizontalHeaderLabels(["출처", "태그", "상세", "독립", "파라미터(JSON)"])
        self.ev_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.ev_tbl)
        body.addLayout(right, 3)

        lay.addLayout(body)
        return w

    # Page 3: Step 3 가설 분기 및 6항목 예측 확인
    def _build_page3_hypotheses(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(32, 20, 32, 16)
        lay.addLayout(
            self._step_header(
                "Step 3   후보 가설 분기 및 TEM 6항목 예측 확인",
                "앞단 단서와 파라미터 조건을 바탕으로 후보 물리 가설을 생성하고, 각 가설이 예측하는 TEM 6항목(Location~Interface)을 확인합니다.",
            )
        )

        bar = QHBoxLayout()
        btn_gen = QPushButton("가설 분기 실행 (새로고침)")
        btn_gen.setObjectName("SubActionBtn")
        btn_gen.clicked.connect(lambda: self._on_gen_hyp(regenerate=True))
        bar.addWidget(btn_gen)
        bar.addStretch()
        lay.addLayout(bar)

        mid = QHBoxLayout()
        self.hyp_tree = QTreeWidget()
        self.hyp_tree.setHeaderLabels(["후보 가설", "초기 신뢰도", "상태"])
        self.hyp_tree.setColumnWidth(0, 260)
        self.hyp_tree.itemClicked.connect(self._on_hyp_click)
        self.hyp_tree.currentItemChanged.connect(lambda cur, _prev: self._on_hyp_click(cur, 0) if cur else None)
        mid.addWidget(self.hyp_tree, 2)

        right = QVBoxLayout()
        self.hyp_meta = QLabel("좌측에서 가설을 선택하면 메커니즘과 6항목 예측이 표시됩니다.")
        self.hyp_meta.setWordWrap(True)
        self.hyp_meta.setStyleSheet("background-color: #f6f8fa; padding: 10px; border-radius: 6px;")
        right.addWidget(self.hyp_meta)

        self.pred_tbl = QTableWidget(0, 4)
        self.pred_tbl.setHorizontalHeaderLabels(["검증 항목", "가중치", "Positive 예측 (지지)", "Negative 예측 (약화)"])
        self.pred_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.pred_tbl)

        self.disc_txt = QPlainTextEdit()
        self.disc_txt.setReadOnly(True)
        self.disc_txt.setMaximumHeight(95)
        right.addWidget(QLabel("판별 조건 (Discriminators) & 매칭 파라미터"))
        right.addWidget(self.disc_txt)

        mid.addLayout(right, 4)
        lay.addLayout(mid)
        return w

    # Page 4: Step 4 TEM 관찰 입력 · 판정 및 백트레킹
    def _build_page4_validation(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(28, 18, 28, 14)
        lay.addLayout(
            self._step_header(
                "Step 4   TEM 실측 입력 · 6항목 판정 및 Mismatch 백트레킹",
                "TEM 관찰 결과와 시편 파라미터(두께, ROI 오프셋 등)를 입력하면 시편 한계 시 자동으로 UNVERIFIABLE 게이트 및 백트레킹이 동작합니다.",
            )
        )

        body = QHBoxLayout()
        left = QVBoxLayout()

        vb = QGroupBox("TEM 관찰 및 판정 입력")
        vf = QFormLayout(vb)
        self.v_hyp = QComboBox()
        self.v_tech = QComboBox()
        self.v_tech.addItems(["STEM_HAADF", "STEM_BF", "TEM", "EDS", "EELS", "HRTEM"])
        self.v_loc = QLineEdit("Target_Node")
        self.v_aspect = QComboBox()
        self.v_aspect.addItems(list(SIX_ASPECTS))
        self.v_obs = QLineEdit("")
        self.v_obs.setPlaceholderText("예: 상단 나노시트 두께 1.5 nm 감소 확인")
        self.v_verifiable = QCheckBox("검증 가능한 시편/조건")
        self.v_verifiable.setChecked(True)
        self.v_risk = QComboBox()
        self.v_risk.addItems(["NONE", "ROI_MISS", "LAMMELA_THICKNESS", "FIB_DAMAGE", "BEAM_DAMAGE", "OVERLAP_OR_LIMIT"])
        self.v_note = QLineEdit("")
        self.v_tem_params = QLineEdit('{"lamella_thickness_nm": 85.0, "roi_offset_nm": 10.0, "accel_kv": 200}')
        self.v_verdict = QComboBox()
        self.v_verdict.addItems(["MATCH", "PARTIAL", "MISMATCH", "UNVERIFIABLE"])
        self.v_rat = QLineEdit("")

        btn_v = QPushButton("판정 반영하기")
        btn_v.setObjectName("SaveBlueBtn")
        btn_v.clicked.connect(self._on_validate)

        vf.addRow("대상 가설", self.v_hyp)
        vf.addRow("분석 기법", self.v_tech)
        vf.addRow("관찰 위치", self.v_loc)
        vf.addRow("검증 항목", self.v_aspect)
        vf.addRow("실측 결과", self.v_obs)
        vf.addRow("", self.v_verifiable)
        vf.addRow("아티팩트 리스크", self.v_risk)
        vf.addRow("리스크 메모", self.v_note)
        vf.addRow("TEM 파라미터(JSON)", self.v_tem_params)
        vf.addRow("판정 (Verdict)", self.v_verdict)
        vf.addRow("판정 근거", self.v_rat)
        vf.addRow("", btn_v)
        left.addWidget(vb)

        bb = QGroupBox("수동 백트레킹 기록 (필요 시)")
        bf = QFormLayout(bb)
        self.b_type = QComboBox()
        self.b_type.addItems(["LOCATION", "MORPHOLOGY", "COMPOSITION", "DISTRIBUTION", "SCALE", "CAUSAL", "SAMPLE_LIMIT"])
        self.b_prem = QLineEdit("")
        self.b_root = QLineEdit("")
        self.b_act = QLineEdit("")
        btn_b = QPushButton("백트레킹 추가")
        btn_b.clicked.connect(self._on_backtrack)
        bf.addRow("불일치 유형", self.b_type)
        bf.addRow("무효화된 전제", self.b_prem)
        bf.addRow("원인 분석", self.b_root)
        bf.addRow("후속 조치", self.b_act)
        bf.addRow("", btn_b)
        left.addWidget(bb)

        right = QVBoxLayout()
        right.addWidget(QLabel("판정 이력"))
        self.val_tbl = QTableWidget(0, 5)
        self.val_tbl.setHorizontalHeaderLabels(["H_ID", "항목", "판정", "점수기여", "실측값"])
        self.val_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.val_tbl)

        right.addWidget(QLabel("백트레킹 로그 (역방향 피드백)"))
        self.bt_tbl = QTableWidget(0, 4)
        self.bt_tbl.setHorizontalHeaderLabels(["백트레킹 레벨", "유형", "무효 전제", "권장 후속 조치"])
        self.bt_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.bt_tbl)

        body.addLayout(left, 2)
        body.addLayout(right, 3)
        lay.addLayout(body)
        return w

    # Page 5: Step 5 4계층 인과 모델 및 Next Best Analysis
    def _build_page5_causal_nba(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(28, 18, 28, 14)
        lay.addLayout(
            self._step_header(
                "Step 5   4계층 인과 모델 정립 및 Next Best Analysis 확인",
                "물리 결함(L1) → 물성/구조(L2) → 소자 동작(L3) → 전기적 이상(L4) 인과 사슬을 확정하고, 추가 검증이 필요한 경우 NBA 추천 순위를 확인합니다.",
            )
        )

        body = QHBoxLayout()
        cb = QGroupBox("4계층 인과 모델 등록")
        cf = QFormLayout(cb)
        self.cm_ver = QLineEdit("M1.0")
        self.cm_phys = QLineEdit("")
        self.cm_phys.setPlaceholderText("L1: 예) 상단 나노시트 두께 감소 및 계면 거칠기 증가")
        self.cm_mat = QLineEdit("")
        self.cm_mat.setPlaceholderText("L2: 예) 유효 채널 단면적 감소 및 계면 산란 증가")
        self.cm_dev = QLineEdit("")
        self.cm_dev.setPlaceholderText("L3: 예) 유효 이동도 저하 및 문턱전압 상승")
        self.cm_elec = QLineEdit("")
        self.cm_elec.setPlaceholderText("L4: 예) 구동 전류(Ion) 22% 하락")
        self.cm_matur = QComboBox()
        self.cm_matur.addItems(["CAUSALLY_SUPPORTED", "MECHANISTICALLY_PLAUSIBLE", "CORRELATED", "OBSERVED"])
        self.cm_sup = QSpinBox()
        self.cm_sup.setRange(0, 999999)
        self.cm_sup.setSpecialValueText("없음(0)")
        self.cm_notes = QLineEdit("")

        btn_cm = QPushButton("인과 모델 저장")
        btn_cm.setObjectName("SaveBlueBtn")
        btn_cm.clicked.connect(self._on_save_cm)

        cf.addRow("모델 버전", self.cm_ver)
        cf.addRow("L1 물리 결함", self.cm_phys)
        cf.addRow("L2 물성/구조 변화", self.cm_mat)
        cf.addRow("L3 소자 동작 영향", self.cm_dev)
        cf.addRow("L4 전기적 결과", self.cm_elec)
        cf.addRow("근거 성숙도", self.cm_matur)
        cf.addRow("대체 Model ID", self.cm_sup)
        cf.addRow("비고", self.cm_notes)
        cf.addRow("", btn_cm)
        body.addWidget(cb, 2)

        right = QVBoxLayout()
        right.addWidget(QLabel("등록된 인과 모델 이력"))
        self.cm_tbl = QTableWidget(0, 6)
        self.cm_tbl.setHorizontalHeaderLabels(["ID", "버전", "상태", "성숙도", "L1 결함", "L4 전기 결과"])
        self.cm_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.cm_tbl)

        right.addWidget(QLabel("Next Best Analysis (다음 우선 분석 추천)"))
        self.nba_tbl = QTableWidget(0, 4)
        self.nba_tbl.setHorizontalHeaderLabels(["우선순위", "추천 분석 액션", "비용", "해결 항목"])
        self.nba_tbl.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.nba_tbl)

        body.addLayout(right, 3)
        lay.addLayout(body)
        return w

    # Page 6: Step 6 완료 및 리포트 내보내기
    def _build_page6_finish(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.addLayout(
            self._step_header(
                "Step 6   분석 완료 및 리포트 내보내기",
                "현재 케이스의 가설·TEM 검증·백트레킹·4계층 인과 모델·NBA 결과를 Markdown(.md)과 JSON(.json) 파일로 저장합니다.",
            )
        )

        self.summary_box = QPlainTextEdit()
        self.summary_box.setReadOnly(True)
        self.summary_box.setStyleSheet("background-color: #f6f8fa; font-size: 13px; padding: 12px;")
        lay.addWidget(self.summary_box, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        btn_export = QPushButton("리포트 저장 (MD / JSON)")
        btn_export.setObjectName("PrimaryBtn")
        btn_export.clicked.connect(self._on_export)
        btn_row.addWidget(btn_export)

        btn_restart = QPushButton("처음으로 (새 케이스)")
        btn_restart.setObjectName("SubActionBtn")
        btn_restart.clicked.connect(lambda: self._go_step(0))
        btn_row.addWidget(btn_restart)

        btn_close = QPushButton("종료")
        btn_close.setObjectName("SaveBlueBtn")
        btn_close.clicked.connect(self.close)
        btn_row.addWidget(btn_close)

        btn_row.addStretch()
        lay.addSpacing(12)
        lay.addLayout(btn_row)
        return w

    # 네비게이션 및 상태 전환 로직
    def _go_step(self, index: int) -> None:
        self.current_step = index
        self.stack.setCurrentIndex(index)
        for i, pill in enumerate(self.step_pills):
            pill.setChecked(i == index)
            if i == index:
                pill.setStyleSheet("background-color: #1f6feb; color: white; border: none;")
            else:
                pill.setStyleSheet("")

        self.nav_bar.setVisible(index not in (0, 6))
        self.btn_prev.setEnabled(index > 0)
        if index == 5:
            self.btn_next.setText("완료 및 리포트 ->")
        else:
            self.btn_next.setText("다음 ->")

        if index == 3:
            self._on_gen_hyp(regenerate=False)
        elif index == 4:
            self._refresh_hyp_combo()
            self._refresh_val_bt()
        elif index == 5:
            self._refresh_causal_nba()
        elif index == 6:
            self._populate_finish_summary()

    def _jump_step(self, index: int) -> None:
        if index > 1 and not self.active_case_id:
            QMessageBox.information(self, "안내", "먼저 Step 1에서 케이스를 생성하거나 상단에서 선택해주세요.")
            self._go_step(1)
            return
        self._go_step(index)

    def _on_prev(self) -> None:
        if self.current_step > 0:
            self._go_step(self.current_step - 1)

    def _on_next(self) -> None:
        step = self.current_step
        if step == 1:
            self._on_save_case_and_next()
            return
        if step == 2:
            if not self._require_case():
                return
            ev_cnt = self.engine.conn.execute(
                "SELECT COUNT(*) AS cnt FROM evidence_items WHERE case_id = ?", (self.active_case_id,)
            ).fetchone()["cnt"]
            if ev_cnt == 0:
                QMessageBox.warning(self, "단서 필요", "최소 1개 이상의 앞단 단서를 추가해주세요.")
                return
            self._go_step(3)
            return
        if step < 6:
            self._go_step(step + 1)

    def _require_case(self) -> Optional[str]:
        if not self.active_case_id:
            QMessageBox.warning(self, "케이스 필요", "먼저 Step 1에서 케이스를 저장하거나 선택하세요.")
            return None
        return self.active_case_id

    def _refresh_cases(self, select_cid: Optional[str] = None) -> None:
        rows = self.engine.conn.execute(
            "SELECT case_id, title, device_arch, circuit_block FROM cases ORDER BY created_at DESC"
        ).fetchall()
        self.case_combo.blockSignals(True)
        self.case_combo.clear()
        for r in rows:
            self.case_combo.addItem(f"{r['case_id']} [{r['device_arch']}/{r['circuit_block']}] {r['title']}", r["case_id"])
        self.case_combo.blockSignals(False)

        if rows:
            target = select_cid or self.active_case_id or rows[0]["case_id"]
            idx = self.case_combo.findData(target)
            if idx < 0:
                idx = 0
            self.case_combo.setCurrentIndex(idx)
            self.active_case_id = self.case_combo.itemData(idx)
            self._refresh_all()

    def _on_case_changed(self, _txt: str) -> None:
        cid = self.case_combo.currentData()
        if cid:
            self.active_case_id = cid
            self._refresh_all()

    def _on_save_case_and_next(self) -> None:
        cid = self.c_id.text().strip()
        if not cid:
            QMessageBox.warning(self, "입력 확인", "Case ID를 입력해주세요.")
            return
        self.engine.create_case(
            case_id=cid,
            title=self.c_title.text().strip() or cid,
            device_arch=self.c_arch.currentText(),
            circuit_block=self.c_circuit.currentText(),
            domain_module=self.c_domain.currentText(),
            target_region=self.c_region.text().strip(),
            electrical_summary=self.c_elec.text().strip(),
            process_context=self.c_proc.text().strip(),
        )
        self.active_case_id = cid
        self._refresh_cases(select_cid=cid)
        self.status_lbl.setText(f"케이스 저장 완료: {cid}")
        self._go_step(2)

    def _on_add_evidence(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        raw_p = self.e_params.text().strip() or "{}"
        try:
            params_dict = json.loads(raw_p)
            if not isinstance(params_dict, dict):
                raise ValueError("JSON 객체({ ... }) 형식이어야 합니다.")
        except Exception as exc:
            QMessageBox.warning(self, "JSON 형식 오류", f"파라미터 JSON을 확인해주세요:\n{exc}")
            return

        self.engine.add_evidence(
            case_id=cid,
            source_type=self.e_src.currentText(),
            tag=self.e_tag.currentText().strip() or "ANOMALY_SIG",
            detail=self.e_detail.text().strip() or "(상세 내용 없음)",
            epistemic_level=self.e_epistemic.currentText(),
            is_independent=self.e_indep.isChecked(),
            params=params_dict,
        )
        self.e_detail.clear()
        self._refresh_ev_tbl()
        self.status_lbl.setText("앞단 단서 및 파라미터가 추가되었습니다.")

    def _on_add_sample_evidence(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        self.engine.add_evidence(
            case_id=cid,
            source_type="EFA",
            tag="ANOMALY_SIG",
            detail="불량 셀 이상 신호 검출",
            epistemic_level="OBSERVED_FACT",
            is_independent=True,
            params={"hotspot_intensity": 1.8},
        )
        self.engine.add_evidence(
            case_id=cid,
            source_type="NANO_PROBING",
            tag="ION_DROP",
            detail="구동 전류(Ion) 22% 하락 및 저항 상승",
            epistemic_level="OBSERVED_FACT",
            is_independent=True,
            params={"ion_drop_pct": 22.0, "r_ratio": 1.6},
        )
        self._refresh_ev_tbl()
        self.status_lbl.setText("샘플 단서 2건(ANOMALY_SIG, ION_DROP)이 자동 추가되었습니다.")

    def _refresh_ev_tbl(self) -> None:
        self.ev_tbl.setRowCount(0)
        if not self.active_case_id:
            return
        rows = self.engine.conn.execute(
            "SELECT * FROM evidence_items WHERE case_id = ? ORDER BY evidence_id DESC", (self.active_case_id,)
        ).fetchall()
        for r in rows:
            idx = self.ev_tbl.rowCount()
            self.ev_tbl.insertRow(idx)
            for c, val in enumerate([r["source_type"], r["tag"], r["detail"], "Y" if r["is_independent"] else "N", r["params_json"]]):
                self.ev_tbl.setItem(idx, c, QTableWidgetItem(str(val)))

    def _on_gen_hyp(self, regenerate: bool = False) -> None:
        cid = self._require_case()
        if not cid:
            return
        hyps = self.engine.generate_hypotheses(cid, regenerate=regenerate)
        self._refresh_hyp_tree()
        self._refresh_hyp_combo()
        self._refresh_causal_nba()
        self.status_lbl.setText(f"후보 가설 {len(hyps)}건 생성 완료")

    def _refresh_hyp_tree(self) -> None:
        self.hyp_tree.clear()
        self.pred_tbl.setRowCount(0)
        self.disc_txt.clear()
        if not self.active_case_id:
            return
        rows = self.engine.conn.execute(
            "SELECT * FROM hypotheses WHERE case_id = ? ORDER BY confidence DESC, hypothesis_id ASC",
            (self.active_case_id,),
        ).fetchall()
        for r in rows:
            it = QTreeWidgetItem([f"[{r['hypothesis_id']}] ({r['code']}) {r['title']}", str(r["confidence"]), r["status"]])
            it.setData(0, Qt.UserRole, dict(r))
            self.hyp_tree.addTopLevelItem(it)
        if rows:
            first = self.hyp_tree.topLevelItem(0)
            self.hyp_tree.setCurrentItem(first)
            self._on_hyp_click(first, 0)

    def _on_hyp_click(self, item: QTreeWidgetItem, _col: int) -> None:
        d = item.data(0, Qt.UserRole)
        if not d:
            return
        self.hyp_meta.setText(f"<b>({d['code']}) {d['title']}</b><br>{d['mechanism_summary']}")
        preds = json.loads(d["predictions_json"])
        self.pred_tbl.setRowCount(0)
        for p in preds:
            idx = self.pred_tbl.rowCount()
            self.pred_tbl.insertRow(idx)
            for c, v in enumerate([p["aspect"], p["weight"], p["positive_prediction"], p["negative_prediction"]]):
                self.pred_tbl.setItem(idx, c, QTableWidgetItem(str(v)))

        discs = json.loads(d["discriminators_json"])
        m_params = json.loads(d.get("matched_params_json") or "[]")
        lines = [f"[매칭 파라미터] {', '.join(m_params) if m_params else '태그 조건 매칭'}", "[핵심 판별 기준]"]
        lines.extend(f"- {x}" for x in discs)
        self.disc_txt.setPlainText("\n".join(lines))

    def _refresh_hyp_combo(self) -> None:
        self.v_hyp.clear()
        if not self.active_case_id:
            return
        rows = self.engine.conn.execute(
            "SELECT hypothesis_id, code, title, status FROM hypotheses WHERE case_id = ? ORDER BY hypothesis_id",
            (self.active_case_id,),
        ).fetchall()
        for r in rows:
            self.v_hyp.addItem(f"[{r['hypothesis_id']}] ({r['code']}) {r['title']} ({r['status']})", r["hypothesis_id"])

    def _on_validate(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        hyp_id = self.v_hyp.currentData()
        if hyp_id is None:
            QMessageBox.warning(self, "가설 필요", "먼저 Step 3에서 가설을 생성하세요.")
            return
        try:
            t_params = json.loads(self.v_tem_params.text().strip() or "{}")
            if not isinstance(t_params, dict):
                raise ValueError("JSON 객체 형식이어야 합니다.")
        except Exception as exc:
            QMessageBox.warning(self, "JSON 오류", f"TEM 파라미터 JSON을 확인하세요:\n{exc}")
            return

        obs_id = self.engine.add_tem_observation(
            case_id=cid,
            technique=self.v_tech.currentText(),
            target_location=self.v_loc.text().strip() or "Target_Node",
            aspect=self.v_aspect.currentText(),
            observed_value=self.v_obs.text().strip(),
            verifiable_flag=self.v_verifiable.isChecked(),
            artifact_risk=self.v_risk.currentText(),
            artifact_note=self.v_note.text().strip(),
            tem_params=t_params,
        )
        res = self.engine.evaluate_aspect_with_gate(
            case_id=cid,
            hypothesis_id=int(hyp_id),
            aspect=self.v_aspect.currentText(),
            requested_verdict=self.v_verdict.currentText(),
            obs_id=obs_id,
            observed_value=self.v_obs.text().strip(),
            rationale=self.v_rat.text().strip(),
        )
        summary = self.engine.summarize_hypothesis(int(hyp_id))
        self._refresh_val_bt()
        self._refresh_hyp_tree()
        self._refresh_hyp_combo()
        self._refresh_causal_nba()
        self.status_lbl.setText(f"판정 완료: {res['verdict']} | 가설 상태: {summary['status']} (S_H={summary['s_h_score']})")

    def _on_backtrack(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        hyp_id = self.v_hyp.currentData()
        self.engine.record_backtrack(
            case_id=cid,
            hypothesis_id=int(hyp_id) if hyp_id is not None else None,
            mismatch_type=self.b_type.currentText(),
            invalidated_premise=self.b_prem.text().strip(),
            root_cause_of_error=self.b_root.text().strip(),
            custom_next_action=self.b_act.text().strip() or None,
        )
        self.b_prem.clear()
        self.b_root.clear()
        self.b_act.clear()
        self._refresh_val_bt()
        self.status_lbl.setText("백트레킹 기록 저장 완료")

    def _refresh_val_bt(self) -> None:
        self.val_tbl.setRowCount(0)
        self.bt_tbl.setRowCount(0)
        if not self.active_case_id:
            return
        for r in self.engine.conn.execute(
            "SELECT * FROM validations WHERE case_id = ? ORDER BY validation_id DESC", (self.active_case_id,)
        ).fetchall():
            idx = self.val_tbl.rowCount()
            self.val_tbl.insertRow(idx)
            for c, v in enumerate([r["hypothesis_id"], r["aspect"], r["verdict"], r["score_contrib"], r["observed_value"] or ""]):
                self.val_tbl.setItem(idx, c, QTableWidgetItem(str(v)))

        for r in self.engine.conn.execute(
            "SELECT * FROM backtracks WHERE case_id = ? ORDER BY backtrack_id DESC", (self.active_case_id,)
        ).fetchall():
            idx = self.bt_tbl.rowCount()
            self.bt_tbl.insertRow(idx)
            for c, v in enumerate([r["backtrack_level"], r["mismatch_type"], r["invalidated_premise"], r["next_action"]]):
                self.bt_tbl.setItem(idx, c, QTableWidgetItem(str(v)))

    def _on_save_cm(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        hyp_id = self.v_hyp.currentData()
        sup_id = self.cm_sup.value()
        self.engine.register_causal_model(
            case_id=cid,
            model_version=self.cm_ver.text().strip() or "M1.0",
            physical_defect=self.cm_phys.text().strip(),
            material_change=self.cm_mat.text().strip(),
            device_effect=self.cm_dev.text().strip(),
            electrical_impact=self.cm_elec.text().strip(),
            evidence_maturity=self.cm_matur.currentText(),
            based_on_hypothesis_id=int(hyp_id) if hyp_id is not None else None,
            supersede_model_id=sup_id if sup_id > 0 else None,
            notes=self.cm_notes.text().strip(),
        )
        self._refresh_causal_nba()
        self.status_lbl.setText("4계층 인과 모델 저장 완료")

    def _current_nba_list(self) -> List[Dict[str, Any]]:
        if not self.active_case_id:
            return []
        hyps = [
            {
                "hypothesis_id": h["hypothesis_id"],
                "confidence": h["confidence"],
                "status": h["status"],
                "predictions": json.loads(h["predictions_json"]),
            }
            for h in self.engine.conn.execute("SELECT * FROM hypotheses WHERE case_id = ?", (self.active_case_id,)).fetchall()
        ]
        vals = [
            dict(v)
            for v in self.engine.conn.execute("SELECT * FROM validations WHERE case_id = ?", (self.active_case_id,)).fetchall()
        ]
        return rank_nba(hyps, vals, self.nba_catalog, top_k=5)

    def _refresh_causal_nba(self) -> None:
        self.cm_tbl.setRowCount(0)
        self.nba_tbl.setRowCount(0)
        if not self.active_case_id:
            return
        for r in self.engine.conn.execute(
            "SELECT * FROM causal_models WHERE case_id = ? ORDER BY model_id DESC", (self.active_case_id,)
        ).fetchall():
            idx = self.cm_tbl.rowCount()
            self.cm_tbl.insertRow(idx)
            for c, v in enumerate([r["model_id"], r["model_version"], r["status"], r["evidence_maturity"], r["physical_defect"], r["electrical_impact"]]):
                self.cm_tbl.setItem(idx, c, QTableWidgetItem(str(v)))

        for rec in self._current_nba_list():
            idx = self.nba_tbl.rowCount()
            self.nba_tbl.insertRow(idx)
            for c, v in enumerate([rec["priority_score"], rec["title"], rec["analysis_cost"], rec["resolves"]]):
                self.nba_tbl.setItem(idx, c, QTableWidgetItem(str(v)))

    def _populate_finish_summary(self) -> None:
        if not self.active_case_id:
            self.summary_box.setPlainText("선택된 케이스가 없습니다.")
            return
        c = self.engine.conn.execute("SELECT * FROM cases WHERE case_id = ?", (self.active_case_id,)).fetchone()
        hyps = self.engine.conn.execute("SELECT * FROM hypotheses WHERE case_id = ?", (self.active_case_id,)).fetchall()
        vals = self.engine.conn.execute("SELECT * FROM validations WHERE case_id = ?", (self.active_case_id,)).fetchall()
        bts = self.engine.conn.execute("SELECT * FROM backtracks WHERE case_id = ?", (self.active_case_id,)).fetchall()
        cms = self.engine.conn.execute("SELECT * FROM causal_models WHERE case_id = ?", (self.active_case_id,)).fetchall()

        lines = [
            f"■ 케이스 ID: {c['case_id']} ({c['title']})",
            f"■ 구조/회로/모듈: {c['device_arch']} / {c['circuit_block']} / {c['domain_module']}",
            f"■ 생성된 후보 가설: {len(hyps)}건 | TEM 검증 기록: {len(vals)}건 | 백트레킹: {len(bts)}건 | 인과 모델: {len(cms)}건",
            "",
            "[가설 상태 요약]",
        ]
        for h in hyps:
            lines.append(f"  - ({h['code']}) {h['title']} -> 상태: {h['status']} (신뢰도: {h['confidence']})")
        self.summary_box.setPlainText("\n".join(lines))

    def _on_export(self) -> None:
        cid = self._require_case()
        if not cid:
            return
        paths = export_reports_v3(self.engine.conn, cid, self._current_nba_list(), self.out_dir)
        QMessageBox.information(
            self,
            "리포트 내보내기 완료",
            f"아래 경로에 리포트가 생성되었습니다.\n\nMarkdown: {paths['md_path']}\nJSON: {paths['json_path']}",
        )

    def _refresh_all(self) -> None:
        self._refresh_ev_tbl()
        self._refresh_hyp_tree()
        self._refresh_hyp_combo()
        self._refresh_val_bt()
        self._refresh_causal_nba()


def run_demo(db_path: str, kb_path: str, out_dir: str) -> None:
    eng = PFALoopEngineV3(db_path=db_path)
    nba_cat = eng.load_kb_from_file(kb_path)
    cid = "DEMO_GAA_SRAM_V3"
    eng.create_case(cid, "GAA SRAM 셀 이상 데모", "GAA", "SRAM", "FEOL", "Cell_Node_1")
    eng.add_evidence(cid, "NANO_PROBING", "ION_DROP", "Ion 감소", "OBSERVED_FACT", True, {"ion_drop_pct": 25.0})
    eng.add_evidence(cid, "EFA", "ANOMALY_SIG", "이상 신호", "OBSERVED_FACT", True, {"x_nm": 100.0})
    hyps = eng.generate_hypotheses(cid)
    obs = eng.add_tem_observation(cid, "STEM_HAADF", "Cell_Node_1", "Morphology", "시트 편차 의심", tem_params={"lamella_thickness_nm": 140.0})
    eng.evaluate_aspect_with_gate(cid, hyps[0]["hypothesis_id"], "Morphology", "MATCH", obs)
    eng.summarize_hypothesis(hyps[0]["hypothesis_id"])
    nba = rank_nba(hyps, [], nba_cat, top_k=3)
    paths = export_reports_v3(eng.conn, cid, nba, out_dir)
    print("데모 완료:", paths)
    eng.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="PFA 역방향 피드백 폐루프 위저드 워크벤치 v3")
    parser.add_argument("--db", default="pfa_loop_v3.db")
    parser.add_argument("--kb", default="pfa_kb_expanded.json")
    parser.add_argument("--out-dir", default="reports")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()

    if args.demo:
        run_demo(args.db, args.kb, args.out_dir)
        return

    app = QApplication(sys.argv)
    win = PFAWizardWindow(db_path=args.db, kb_path=args.kb, out_dir=args.out_dir)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
