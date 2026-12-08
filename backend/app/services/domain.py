"""跨模块领域逻辑：实现10组跨模块贯通数据链路。

链路清单：
1. 传感器部署(确认部署) → 自动关联到桥梁档案
2. 应变数据(数据校验) → 关联到对应的传感器
3. 振动数据(频谱分析) → 关联到对应的传感器
4. 位移监测(核对数据) → 关联到对应的传感器
5. 损伤预测(审核预测) → 关联到对应桥梁的病害记录
6. 荷载试验(确认正常/标记异常) → 触发维修方案创建
7. 巡检任务(完成任务) → 关联到桥梁档案
8. 病害记录(确认病害) → 关联桥梁档案状态
9. 腐蚀监测(标记维修) → 触发病害记录创建
10. 报告生成(审核发布) → 关联损伤预测与监测数据
"""

from __future__ import annotations

from typing import Any

from app.store import store


def on_sensor_confirmed(entry: dict[str, Any]):
    """传感器部署确认后，自动关联到桥梁档案。

    跨模块链路 #1：传感器部署 → 桥梁档案
    如果传感器备注中包含桥梁名称，则建立跨模块引用。
    """
    remark = entry.get("备注说明", "")
    pos = entry.get("安装位置", "")
    # 尝试从安装位置或备注中提取桥梁关联
    bridge_name = None
    for b_row in store.rows("bridge_register"):
        bname = b_row.get("桥梁名称", "")
        if bname and (bname in remark or bname in pos):
            bridge_name = bname
            break
    if not bridge_name:
        # 默认关联到第一条已建档的桥梁
        for b_row in store.rows("bridge_register"):
            if b_row.get("status") == "已建档":
                bridge_name = b_row["桥梁名称"]
                break
    if bridge_name:
        store.add_cross_ref("sensor_deploy", entry["id"], "bridge_register",
                            _find_bridge_id(bridge_name), "sensor_to_bridge")


def _find_bridge_id(bridge_name: str) -> int:
    for row in store.rows("bridge_register"):
        if row.get("桥梁名称") == bridge_name:
            return row["id"]
    return -1


def _find_sensor_id(sensor_no: str) -> int:
    for row in store.rows("sensor_deploy"):
        if row.get("传感器编号") == sensor_no:
            return row["id"]
    return -1


def _find_defect_id(defect_no: str) -> int:
    for row in store.rows("defect_record"):
        if row.get("病害编号") == defect_no:
            return row["id"]
    return -1


def _link_confirmed_data_to_sensor(module: str, entry: dict[str, Any]):
    """确认类动作落地后，按传感器编号把记录写进所匹配设备的关联清单。

    - 设备按「传感器编号」精确匹配，与三个确认入口原先的匹配方式一致；
    - 设备缺失时不写关联：动作本身已被合法接受，状态保留，仅无设备关联；
    - 中断后重试依赖 cross_refs 主键去重（INSERT OR IGNORE），
      回执可恢复且不会重复落关联。
    """
    sensor_no = entry.get("传感器编号", "")
    sid = _find_sensor_id(sensor_no)
    if sid > 0:
        store.add_cross_ref(module, entry["id"], "sensor_deploy", sid, "data_to_sensor")


def on_strain_checked(entry: dict[str, Any]):
    """应变数据校验后，关联到对应的传感器。

    跨模块链路 #2：应变数据 → 传感器部署
    通过传感器编号建立关联。
    """
    _link_confirmed_data_to_sensor("strain_data", entry)


def on_vibration_analyzed(entry: dict[str, Any]):
    """振动数据频谱分析后，关联到对应的传感器。

    跨模块链路 #3：振动数据 → 传感器部署
    """
    _link_confirmed_data_to_sensor("vibration_data", entry)


def on_displacement_reviewed(entry: dict[str, Any]):
    """位移监测核对后，关联到对应的传感器。

    跨模块链路 #4：位移监测 → 传感器部署
    """
    _link_confirmed_data_to_sensor("displacement_data", entry)


def on_damage_predicted(entry: dict[str, Any]):
    """损坏预测审核后，关联到对应桥梁的病害记录。

    跨模块链路 #5：损伤预测 → 病害记录
    根据对应桥梁找到该桥下的病害记录并建立关联。
    """
    bridge_name = entry.get("对应桥梁", "")
    defect_rows = [
        row for row in store.rows("defect_record")
        if row.get("对应桥梁") == bridge_name
    ]
    for d_row in defect_rows:
        store.add_cross_ref("damage_predict", entry["id"], "defect_record", d_row["id"],
                            "predict_to_defect")


def on_load_test_result(entry: dict[str, Any], abnormal: bool = False):
    """荷载试验出结果后，关联到对应桥梁的已有维修方案。

    跨模块链路 #6：荷载试验 → 维修方案
    找到同一桥梁下的维修方案并建立关联。
    """
    if not abnormal:
        return
    bridge_name = entry.get("对应桥梁", "")
    # 找对应桥梁下已有的维修方案
    for rp_row in store.rows("repair_plan"):
        defect_ref = rp_row.get("对应病害", "")
        for d_row in store.rows("defect_record"):
            if d_row.get("病害编号") == defect_ref and d_row.get("对应桥梁") == bridge_name:
                store.add_cross_ref("load_test", entry["id"], "repair_plan", rp_row["id"],
                                    "test_to_repair")
                return
    # 如果没有已有维修方案，就关联到接口的病害记录
    for d_row in store.rows("defect_record"):
        if d_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("load_test", entry["id"], "defect_record", d_row["id"],
                                "test_to_defect")
            return


def on_inspection_done(entry: dict[str, Any]):
    """巡检任务完成后，关联到桥梁档案。

    跨模块链路 #7：巡检任务 → 桥梁档案
    """
    bridge_name = entry.get("对应桥梁", "")
    bid = _find_bridge_id(bridge_name)
    if bid > 0:
        store.add_cross_ref("inspection_task", entry["id"], "bridge_register", bid,
                            "inspection_to_bridge")


def on_defect_confirmed(entry: dict[str, Any]):
    """病害记录确认后，关联桥梁档案状态。

    跨模块链路 #8：病害记录 → 桥梁档案
    """
    bridge_name = entry.get("对应桥梁", "")
    bid = _find_bridge_id(bridge_name)
    if bid > 0:
        store.add_cross_ref("defect_record", entry["id"], "bridge_register", bid,
                            "defect_to_bridge")


def on_corrosion_needs_repair(entry: dict[str, Any]):
    """腐蚀监测标记维修后，关联到对应桥梁的已有病害记录。

    跨模块链路 #9：腐蚀监测 → 病害记录
    找到同一桥梁下已存在的病害记录并建立关联。
    """
    bridge_name = entry.get("对应桥梁", "")
    for d_row in store.rows("defect_record"):
        if d_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("corrosion_monitor", entry["id"], "defect_record", d_row["id"],
                                "corrosion_to_defect")
            return


def on_report_published(entry: dict[str, Any]):
    """报告发布后，关联损伤预测与监测数据。

    跨模块链路 #10：报告生成 → 损伤预测 + 传感器数据
    """
    bridge_name = entry.get("对应桥梁", "")
    # 关联损伤预测
    for p_row in store.rows("damage_predict"):
        if p_row.get("对应桥梁") == bridge_name:
            store.add_cross_ref("report_generate", entry["id"], "damage_predict", p_row["id"],
                                "report_to_predict")
    # 关联所有监测数据
    monitor_modules = ["strain_data", "vibration_data", "displacement_data",
                       "temperature_monitor", "wind_monitor"]
    for m_name in monitor_modules:
        for m_row in store.rows(m_name):
            if (m_row.get("对应桥梁") == bridge_name or
                m_row.get("桥梁名称") == bridge_name):
                store.add_cross_ref("report_generate", entry["id"], m_name, m_row["id"],
                                    "report_to_monitor")