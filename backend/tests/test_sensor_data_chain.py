"""传感器溯源与设备数据链测试：确认动作落关联、缺设备保留状态、
数据链快照一致性与停用设备回查。

运行方式：
    cd backend
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading

# 与 test_cross_module.py 共用同一存储单例；env 仅在其未设置时兜底
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault(
    "WORKBENCH_DB",
    os.path.join(tempfile.mkdtemp(prefix="test_db_"), "workbench.sqlite3"),
)

import pytest
from fastapi import HTTPException

from app.store import store
from app.routers.cross_ref import sensor_data_chain
from app.services.sensor_deploy import SensorDeployService
from app.services.strain_data import StrainDataService
from app.services.vibration_data import VibrationDataService
from app.services.displacement_data import DisplacementDataService


def _make_sensor(sensor_no: str) -> dict:
    service = SensorDeployService()
    sensor, missing = service.create_entry({
        "传感器编号": sensor_no, "传感器类型": "应变计",
        "安装位置": "测试桥跨中", "备注说明": "数据链测试设备",
    })
    assert sensor is not None, f"登记传感器失败: {missing}"
    return sensor


# ===== 确认动作的传感器溯源 =====

class TestSensorTraceability:
    """三个确认入口仍按传感器编号写对应关系到设备关联清单。"""

    @pytest.mark.parametrize("sensor_no,service_cls,module,action,values,target_status", [
        ("SENS-811", StrainDataService, "strain_data", "数据校验",
         {"记录编号": "STRA-811", "传感器编号": "SENS-811", "应变值": "100"}, "已校验"),
        ("SENS-812", VibrationDataService, "vibration_data", "频谱分析",
         {"记录编号": "VIBR-812", "传感器编号": "SENS-812", "振动频率": "3.8"}, "已分析"),
        ("SENS-813", DisplacementDataService, "displacement_data", "核对数据",
         {"记录编号": "DISP-813", "传感器编号": "SENS-813", "水平位移": "12"}, "已核对"),
    ])
    def test_confirmation_links_to_matched_sensor(
        self, sensor_no, service_cls, module, action, values, target_status,
    ):
        sensor = _make_sensor(sensor_no)
        service = service_cls()
        entry, missing = service.create_entry(values)
        assert entry is not None, f"登记失败: {missing}"

        confirmed, msg = service.run_action(entry["id"], action)
        assert confirmed is not None, f"{action}失败: {msg}"
        assert confirmed["status"] == target_status

        # 出向：记录按传感器编号关联到匹配的设备
        outgoing = store.get_cross_refs(module, entry["id"])["outgoing"]
        sensor_refs = [r for r in outgoing if r["ref_type"] == "data_to_sensor"]
        assert len(sensor_refs) == 1, f"应写一条设备关联, got {outgoing}"
        assert sensor_refs[0]["module"] == "sensor_deploy"
        assert sensor_refs[0]["id"] == sensor["id"]

        # 入向：确认结果落到设备的关联清单内
        incoming = store.get_cross_refs("sensor_deploy", sensor["id"])["incoming"]
        assert any(
            r["module"] == module and r["id"] == entry["id"] and r["ref_type"] == "data_to_sensor"
            for r in incoming
        ), f"设备关联清单应含该确认记录, got {incoming}"

    @pytest.mark.parametrize("service_cls,module,action,values,target_status", [
        (StrainDataService, "strain_data", "数据校验",
         {"记录编号": "STRA-819", "传感器编号": "SENS-999", "应变值": "100"}, "已校验"),
        (VibrationDataService, "vibration_data", "频谱分析",
         {"记录编号": "VIBR-819", "传感器编号": "SENS-999", "振动频率": "3.8"}, "已分析"),
        (DisplacementDataService, "displacement_data", "核对数据",
         {"记录编号": "DISP-819", "传感器编号": "SENS-999", "水平位移": "12"}, "已核对"),
    ])
    def test_missing_sensor_keeps_status_without_link(
        self, service_cls, module, action, values, target_status,
    ):
        """缺设备时已合法接受的动作保留各自状态，并且无设备关联。"""
        assert store.find_by_field("sensor_deploy", "传感器编号", "SENS-999") is None
        service = service_cls()
        entry, missing = service.create_entry(values)
        assert entry is not None, f"登记失败: {missing}"

        confirmed, msg = service.run_action(entry["id"], action)
        assert confirmed is not None, f"缺设备时{action}仍应被接受: {msg}"
        assert confirmed["status"] == target_status

        outgoing = store.get_cross_refs(module, entry["id"])["outgoing"]
        sensor_refs = [r for r in outgoing if r["ref_type"] == "data_to_sensor"]
        assert sensor_refs == [], f"缺设备时不应写设备关联, got {sensor_refs}"

    def test_interrupted_confirmation_retry_restores_same_receipt(self):
        """确认回应中断后重试：返回同一回执，关联不重复落。"""
        _make_sensor("SENS-817")
        service = StrainDataService()
        entry, _ = service.create_entry(
            {"记录编号": "STRA-817", "传感器编号": "SENS-817", "应变值": "95"})

        first, _ = service.run_action(entry["id"], "数据校验")
        second, _ = service.run_action(entry["id"], "数据校验")
        assert first is not None and second is not None
        assert first["id"] == second["id"] == entry["id"]
        assert first["status"] == second["status"] == "已校验"

        outgoing = store.get_cross_refs("strain_data", entry["id"])["outgoing"]
        sensor_refs = [r for r in outgoing if r["ref_type"] == "data_to_sensor"]
        assert len(sensor_refs) == 1, f"重试不应重复落关联, got {sensor_refs}"


# ===== 设备数据链查询 =====

class TestSensorDataChain:
    """设备数据链：按登记号查回三类真实数据，快照一致，停用可查。"""

    def test_unknown_sensor_404(self):
        with pytest.raises(HTTPException) as exc_info:
            sensor_data_chain("SENS-000")
        assert exc_info.value.status_code == 404

    def test_chain_reads_valid_point_in_time_between_commits(self):
        """先落应变再落振动：两笔之间读到仅应变，两笔之后读到两者。"""
        _make_sensor("SENS-814")

        chain = sensor_data_chain("SENS-814")
        assert chain["sensor"]["传感器编号"] == "SENS-814"
        assert chain["data_links"] == {}
        assert chain["total_data_count"] == 0

        strain_service = StrainDataService()
        s_entry, _ = strain_service.create_entry(
            {"记录编号": "STRA-814", "传感器编号": "SENS-814", "应变值": "110"})
        assert s_entry is not None

        # 恰好在两笔提交之间读取：只见应变，不见振动
        chain = sensor_data_chain("SENS-814")
        assert set(chain["data_links"]) == {"strain_data"}
        assert [r["记录编号"] for r in chain["data_links"]["strain_data"]] == ["STRA-814"]
        assert chain["total_data_count"] == 1

        vib_service = VibrationDataService()
        v_entry, _ = vib_service.create_entry(
            {"记录编号": "VIBR-814", "传感器编号": "SENS-814", "振动频率": "4.1"})
        assert v_entry is not None

        # 两笔都提交后：应变与振动同时可见
        chain = sensor_data_chain("SENS-814")
        assert set(chain["data_links"]) == {"strain_data", "vibration_data"}
        assert chain["total_data_count"] == 2

    def test_snapshot_never_sees_torn_combination(self):
        """快照打开期间并发登记振动：快照内看不到半途组合。

        先落的应变在快照内可见，后落的振动对快照不可见——
        绝不会出现旧应变配新振动这种从未成立过的组合。
        """
        _make_sensor("SENS-816")
        strain_service = StrainDataService()
        s_entry, _ = strain_service.create_entry(
            {"记录编号": "STRA-816", "传感器编号": "SENS-816", "应变值": "120"})
        assert s_entry is not None

        started = threading.Event()
        observed = {}

        def reader():
            with store.read_snapshot() as read:
                observed["strain"] = read("strain_data")
                started.set()
                observed["vibration"] = read("vibration_data")

        t = threading.Thread(target=reader)
        t.start()
        assert started.wait(timeout=5), "快照读取应已开始"
        # 快照打开期间提交新振动数据（其提交在快照关闭后才生效）
        vib_service = VibrationDataService()
        v_entry, missing = vib_service.create_entry(
            {"记录编号": "VIBR-816", "传感器编号": "SENS-816", "振动频率": "4.2"})
        t.join(timeout=15)
        assert v_entry is not None, f"登记失败: {missing}"
        assert not t.is_alive(), "快照读取线程应已结束"

        snap_strain_ids = {row["id"] for row in observed["strain"]}
        snap_vib_ids = {row["id"] for row in observed["vibration"]}
        assert s_entry["id"] in snap_strain_ids, "先落的应变应在快照内可见"
        assert v_entry["id"] not in snap_vib_ids, "后落的振动对快照不可见"
        # 快照关闭后的最新读取能看到两笔
        assert v_entry["id"] in {row["id"] for row in store.rows("vibration_data")}

    def test_chain_available_for_deactivated_sensor(self):
        """设备停用后仍可回查其三类数据与既有确认凭据。"""
        sensor = _make_sensor("SENS-815")
        sensor_service = SensorDeployService()
        confirmed, _ = sensor_service.run_action(sensor["id"], "确认部署")
        assert confirmed["status"] == "运行中"

        strain_service = StrainDataService()
        s_entry, _ = strain_service.create_entry(
            {"记录编号": "STRA-815", "传感器编号": "SENS-815", "应变值": "88"})
        checked, _ = strain_service.run_action(s_entry["id"], "数据校验")
        assert checked["status"] == "已校验"

        stopped, _ = sensor_service.run_action(sensor["id"], "停用设备")
        assert stopped["status"] == "已停用"

        chain = sensor_data_chain("SENS-815")
        assert chain["sensor"]["status"] == "已停用"
        assert [r["记录编号"] for r in chain["data_links"]["strain_data"]] == ["STRA-815"]
        assert chain["data_links"]["strain_data"][0]["status"] == "已校验"

        # 原签认凭据仍可回查：应变记录到该设备的关联仍在
        outgoing = store.get_cross_refs("strain_data", s_entry["id"])["outgoing"]
        assert any(
            r["ref_type"] == "data_to_sensor" and r["id"] == sensor["id"]
            for r in outgoing
        )


# ===== 一致快照读取 =====

class TestReadModulesSnapshot:
    """store.read_modules 的跨模块一致读。"""

    def test_read_modules_returns_requested_modules(self):
        snapshot = store.read_modules(["strain_data", "vibration_data", "strain_data"])
        assert set(snapshot) == {"strain_data", "vibration_data"}
        assert snapshot["strain_data"] == store.rows("strain_data")
        assert snapshot["vibration_data"] == store.rows("vibration_data")

    def test_read_snapshot_reflects_state_at_open(self):
        """快照读到打开时点的已提交状态，且快照内重复读取稳定一致。"""
        _make_sensor("SENS-818")
        with store.read_snapshot() as read:
            first = read("sensor_deploy")
            second = read("sensor_deploy")
        assert first == second
        assert any(row.get("传感器编号") == "SENS-818" for row in first)
