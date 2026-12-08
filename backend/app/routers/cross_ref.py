"""跨模块关联查询 API：桥梁全景视图、数据溯源、关联链路追踪。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.store import store

router = APIRouter(prefix="/api/cross", tags=["跨模块关联"])


@router.get("/bridge/{bridge_name}/relations")
def bridge_relations(bridge_name: str) -> dict[str, Any]:
    """获取指定桥梁的所有关联业务数据全景视图。"""
    related = store.get_bridge_related(bridge_name)
    bridge = None
    for row in store.rows("bridge_register"):
        if row.get("桥梁名称") == bridge_name:
            bridge = row
            break
    if not bridge:
        raise HTTPException(status_code=404, detail=f"桥梁 '{bridge_name}' 不存在")
    return {
        "bridge": bridge,
        "related": {
            k: [_summarize(k, r) for r in v]
            for k, v in related.items() if v
        },
        "total_links": sum(len(v) for v in related.values() if v),
    }


@router.get("/refs/{module}/{entry_id}")
def entry_refs(module: str, entry_id: int) -> dict[str, Any]:
    """获取某个记录的跨模块引用（入向+出向）。"""
    refs = store.get_cross_refs(module, entry_id)
    entry = store.find(module, entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail=f"记录 {module}/{entry_id} 不存在")
    return {
        "entry": _summarize(module, entry),
        "refs": refs,
        "total_outgoing": len(refs["outgoing"]),
        "total_incoming": len(refs["incoming"]),
    }


@router.get("/sensor/{sensor_no}/data")
def sensor_data_chain(sensor_no: str) -> dict[str, Any]:
    """获取某个传感器所关联的所有监测数据（应变、振动、位移）。

    设备档案与三类监测数据在同一事务快照里读取：并发登记只能整体落在
    快照之前或之后，数据链不会拼出从未成立过的组合（如旧应变配新振动）。
    """
    modules = ["sensor_deploy", "strain_data", "vibration_data", "displacement_data"]
    snapshot = store.read_modules(modules)

    sensor_rows = _match_field(snapshot["sensor_deploy"], "传感器编号", sensor_no)
    if not sensor_rows:
        raise HTTPException(status_code=404, detail=f"传感器 '{sensor_no}' 不存在")

    data_types = {}
    for module in ["strain_data", "vibration_data", "displacement_data"]:
        matches = _match_field(snapshot[module], "传感器编号", sensor_no)
        if matches:
            data_types[module] = [_summarize(module, m) for m in matches]

    return {
        "sensor": _summarize("sensor_deploy", sensor_rows[0]),
        "data_links": data_types,
        "total_data_count": sum(len(v) for v in data_types.values()),
    }


@router.get("/predict/{predict_id}/defects")
def predict_defect_chain(predict_id: int) -> dict[str, Any]:
    """获取某个损伤预测所关联的病害记录。"""
    prediction = store.find("damage_predict", predict_id)
    if not prediction:
        raise HTTPException(status_code=404, detail=f"预测结果 {predict_id} 不存在")

    bridge_name = prediction.get("对应桥梁", "")
    defects = store.list_by_field("defect_record", "对应桥梁", bridge_name)

    return {
        "prediction": _summarize("damage_predict", prediction),
        "linked_defects": [_summarize("defect_record", d) for d in defects],
        "defect_count": len(defects),
    }


@router.get("/load-test/{test_id}/repair-plan")
def load_test_repair_chain(test_id: int) -> dict[str, Any]:
    """获取荷载试验触发创建的维修方案。"""
    load = store.find("load_test", test_id)
    if not load:
        raise HTTPException(status_code=404, detail=f"荷载试验 {test_id} 不存在")

    refs = store.get_cross_refs("load_test", test_id)
    repair_refs = [r for r in refs["outgoing"] if r["ref_type"] == "test_to_repair"]

    return {
        "load_test": _summarize("load_test", load),
        "triggered_repairs": [
            r for r in repair_refs if r.get("summary")
        ],
        "has_repair": len(repair_refs) > 0,
    }


def _match_field(rows: list[dict[str, Any]], field: str, value: str) -> list[dict[str, Any]]:
    """与 store.find_by_field / list_by_field 相同的精确匹配语义。"""
    return [row for row in rows if str(row.get(field, "")) == value]


def _summarize(module: str, row: dict[str, Any]) -> dict[str, Any]:
    """提取记录的关键摘要字段。"""
    key_fields = {
        "bridge_register": ["id", "桥梁编号", "桥梁名称", "结构类型", "status"],
        "sensor_deploy": ["id", "传感器编号", "传感器类型", "安装位置", "status"],
        "strain_data": ["id", "记录编号", "传感器编号", "应变值", "温度补偿", "status"],
        "vibration_data": ["id", "记录编号", "传感器编号", "振动频率", "振幅峰值", "status"],
        "displacement_data": ["id", "记录编号", "传感器编号", "水平位移", "竖向位移", "status"],
        "inspection_task": ["id", "任务编号", "对应桥梁", "巡检类型", "status"],
        "defect_record": ["id", "病害编号", "对应桥梁", "病害类型", "严重等级", "status"],
        "repair_plan": ["id", "方案编号", "对应病害", "维修工艺", "status"],
        "load_test": ["id", "试验编号", "对应桥梁", "试验类型", "status"],
        "corrosion_monitor": ["id", "记录编号", "对应桥梁", "检测部位", "腐蚀等级", "status"],
        "cable_force": ["id", "记录编号", "对应桥梁", "拉索编号", "偏差率", "status"],
        "temperature_monitor": ["id", "记录编号", "对应桥梁", "箱梁温度", "温差效应", "status"],
        "tendon_monitor": ["id", "记录编号", "对应桥梁", "钢束编号", "损失率", "status"],
        "damage_predict": ["id", "预测编号", "对应桥梁", "损伤类型", "发生概率", "status"],
        "bearing_monitor": ["id", "记录编号", "对应桥梁", "支座编号", "status"],
        "wind_monitor": ["id", "记录编号", "对应桥梁", "风速值", "涡振振幅", "status"],
        "expansion_joint": ["id", "记录编号", "对应桥梁", "缝编号", "开合量", "status"],
        "crack_monitor": ["id", "记录编号", "对应桥梁", "裂缝位置", "裂缝宽度", "status"],
        "ai_model_config": ["id", "模型编号", "模型名称", "预测目标", "status"],
        "report_generate": ["id", "报告编号", "对应桥梁", "报告类型", "评估等级", "status"],
    }
    fields = key_fields.get(module, ["id", "status"])
    return {k: row.get(k) for k in fields if k in row}