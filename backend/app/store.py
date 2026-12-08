"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS cross_refs ("
                "  source_module TEXT NOT NULL, source_id INTEGER NOT NULL,"
                "  target_module TEXT NOT NULL, target_id INTEGER NOT NULL,"
                "  ref_type TEXT NOT NULL,"
                "  PRIMARY KEY (source_module, source_id, target_module, target_id, ref_type)"
                ")"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def read_snapshot(self):
        """打开跨模块一致读快照：快照内的所有读取看到同一有效时点。

        快照期间并发的提交要么整体落在快照开始之前（可见），要么整体
        落在快照结束之后（不可见），绝不会拼出从未成立过的组合。
        """
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            yield lambda module: self.read(db, module)

    def read_modules(self, modules):
        """在单个一致快照里读取多个模块，供设备数据链等跨模块查询使用。"""
        names = list(dict.fromkeys(modules))
        active = self.active.get()
        if active:
            db, current, records = active
            return {
                name: (records if name == current else self.read(db, name))
                for name in names
            }
        with self.read_snapshot() as read:
            return {name: read(name) for name in names}

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def find_by_field(self, module, field: str, value: str):
        """按字段值查找记录（返回第一条匹配项）。"""
        for row in self.rows(module):
            if str(row.get(field, "")) == value:
                return row
        return None

    def list_by_field(self, module, field: str, value: str):
        """按字段值查找所有匹配记录。"""
        return [
            row for row in self.rows(module)
            if str(row.get(field, "")) == value
        ]

    def add_cross_ref(self, source_module: str, source_id: int,
                      target_module: str, target_id: int, ref_type: str):
        """添加跨模块引用关系。"""
        active = self.active.get()
        if active:
            db = active[0]
            db.execute(
                "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                (source_module, source_id, target_module, target_id, ref_type),
            )
            return
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                (source_module, source_id, target_module, target_id, ref_type),
            )

    def remove_cross_ref(self, source_module: str, source_id: int,
                         target_module: str, target_id: int, ref_type: str):
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM cross_refs WHERE source_module=? AND source_id=? "
                "AND target_module=? AND target_id=? AND ref_type=?",
                (source_module, source_id, target_module, target_id, ref_type),
            )

    def get_cross_refs(self, module: str, entry_id: int):
        """获取某个记录的所有跨模块引用（出向+入向）。"""
        with closing(self.connect()) as db:
            outgoing = db.execute(
                "SELECT target_module, target_id, ref_type FROM cross_refs "
                "WHERE source_module=? AND source_id=?",
                (module, entry_id),
            ).fetchall()
            incoming = db.execute(
                "SELECT source_module, source_id, ref_type FROM cross_refs "
                "WHERE target_module=? AND target_id=?",
                (module, entry_id),
            ).fetchall()
        result = {"outgoing": [], "incoming": []}
        for tm, tid, rt in outgoing:
            target = self.find(tm, tid) if tid else None
            result["outgoing"].append({
                "module": tm, "id": tid, "ref_type": rt,
                "summary": self._summary(tm, target) if target else None,
            })
        for sm, sid, rt in incoming:
            source = None
            for row in self.rows(sm):
                if row["id"] == sid:
                    source = row
                    break
            result["incoming"].append({
                "module": sm, "id": sid, "ref_type": rt,
                "summary": self._summary(sm, source) if source else None,
            })
        return result

    @staticmethod
    def _summary(module, row):
        """从记录中提取摘要信息。"""
        title_fields = {
            "bridge_register": "桥梁名称",
            "sensor_deploy": "传感器编号",
            "strain_data": "记录编号",
            "vibration_data": "记录编号",
            "displacement_data": "记录编号",
            "inspection_task": "任务编号",
            "defect_record": "病害编号",
            "repair_plan": "方案编号",
            "load_test": "试验编号",
            "corrosion_monitor": "记录编号",
            "cable_force": "记录编号",
            "temperature_monitor": "记录编号",
            "tendon_monitor": "记录编号",
            "damage_predict": "预测编号",
            "bearing_monitor": "记录编号",
            "wind_monitor": "记录编号",
            "expansion_joint": "记录编号",
            "crack_monitor": "记录编号",
            "ai_model_config": "模型名称",
            "report_generate": "报告编号",
        }
        field = title_fields.get(module)
        if field:
            return f"{row.get(field, '')} ({row.get('status', '')})"
        return f"id={row.get('id')} ({row.get('status', '')})"

    def get_bridge_related(self, bridge_name: str):
        """获取某个桥梁的所有关联业务数据。"""
        modules_to_check = [
            "sensor_deploy", "strain_data", "vibration_data", "displacement_data",
            "inspection_task", "defect_record", "repair_plan", "load_test",
            "corrosion_monitor", "cable_force", "temperature_monitor",
            "tendon_monitor", "damage_predict", "bearing_monitor",
            "wind_monitor", "expansion_joint", "crack_monitor",
            "report_generate",
        ]
        # 模块匹配桥梁名称的字段
        match_fields = {
            "sensor_deploy": ["安装位置", "备注说明"],
            "repair_plan": ["对应病害"],  # 需要二次匹配
        }
        result = {}
        with closing(self.connect()) as db:
            for m_name in modules_to_check:
                rows = self.read(db, m_name)
                fields_to_check = match_fields.get(m_name, ["对应桥梁", "桥梁名称"])
                matches = []
                for row in rows:
                    if any(
                        bridge_name in str(row.get(f, ""))
                        for f in fields_to_check
                    ):
                        matches.append(row)
                if matches:
                    result[m_name] = matches
        # 维修方案需要二次匹配：通过对应病害 -> 病害的对应桥梁
        if "repair_plan" not in result:
            defect_by_bridge = result.get("defect_record", [])
            defect_nos = {d.get("病害编号") for d in defect_by_bridge}
            repair_rows = [
                row for row in store.rows("repair_plan")
                if row.get("对应病害", "") in defect_nos
            ]
            if repair_rows:
                result["repair_plan"] = repair_rows
        return result

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
