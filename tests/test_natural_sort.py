from app.services.query import natural_key


def test_ports_natural_order() -> None:
    ids = ["CL10-A", "CL2-A", "CL1-B", "CL1-A"]
    assert sorted(ids, key=natural_key) == ["CL1-A", "CL1-B", "CL2-A", "CL10-A"]


def test_hex_ids_numeric_order() -> None:
    ids = ["00:01:00", "00:00:FF", "00:00:0A", "00:00:09"]
    assert sorted(ids, key=natural_key) == ["00:00:09", "00:00:0A", "00:00:FF", "00:01:00"]
    assert sorted(["10", "0A", "09", "5F"], key=natural_key) == ["09", "0A", "10", "5F"]


def test_mixed_ids_do_not_crash() -> None:
    ids = ["MPU-010/00", "Storage System", "00:00:01", "CL1-A/01/1", "MPU-010/10", "MPU-010/2"]
    ordered = sorted(ids, key=natural_key)
    assert ordered[0] == "00:00:01"
    assert ordered.index("MPU-010/2") < ordered.index("MPU-010/10")


def test_compound_ids_segment_wise() -> None:
    """LDEV/Basic IDs are '<parity group>/<LDEV>': both parts sort naturally."""
    ids = ["1-10/00:00:01", "1-2/00:FE:F4", "1-2/00:FE:0A", "1-1/00:FE:FD"]
    assert sorted(ids, key=natural_key) == [
        "1-1/00:FE:FD",
        "1-2/00:FE:0A",
        "1-2/00:FE:F4",
        "1-10/00:00:01",
    ]
    # MPU TOP20 IDs: MPU / process / LDEV
    top = ["MPU-010/GC/00:00:1A", "MPU-010/GC/00:00:04", "MPU-002/GC/00:00:FF"]
    assert sorted(top, key=natural_key) == [
        "MPU-002/GC/00:00:FF",
        "MPU-010/GC/00:00:04",
        "MPU-010/GC/00:00:1A",
    ]
