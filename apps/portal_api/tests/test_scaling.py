from datetime import UTC, datetime, timedelta
from pathlib import Path

from portal_api import scaling


def test_missing_stale_limited_and_active_readings(tmp_path: Path) -> None:
    path = tmp_path / "snapshot"
    assert scaling.read("").current is None
    path.write_text("[]")
    assert scaling.read(str(path)).current is None
    now = datetime.now(UTC)
    conditions = [{"type": key, "status": "True"} for key in ("ScalingActive", "AbleToScale")]
    src = dict(
        kind="HorizontalPodAutoscaler",
        apiVersion="autoscaling/v2",
        metadata={"name": "demo"},
        spec={"maxReplicas": 6, "metrics": []},
        status={"currentReplicas": 2, "desiredReplicas": 4, "conditions": conditions},
    )
    assert scaling.summarize(src, now, now).status == "扩容中"
    conditions.append({"type": "ScalingLimited", "status": "True"})
    assert scaling.summarize(src, now, now).status == "已触及伸缩边界"
    assert "过期" in scaling.summarize(src, now, now + timedelta(minutes=6)).status
