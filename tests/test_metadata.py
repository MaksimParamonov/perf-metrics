from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.ingest.metadata import MetadataError, infer_interval_sec, parse_metadata

FIXTURE = Path(__file__).parent / "fixtures" / "export_day1" / "export_day1" / "export_metadata.csv"


def test_parse_fixture_metadata() -> None:
    meta = parse_metadata(FIXTURE.read_bytes())
    assert meta.serial == "123456"
    assert meta.model == "VSP One B85"
    assert meta.sampling_sec == 60
    assert meta.period_from is None and meta.period_to is None


def test_parse_with_period_and_bom() -> None:
    data = (
        '﻿"Serial Number","Product Name","From","To","Sampling"\n'
        '"9","VSP","2026/11/10 10:00","2026/11/11 10:00","5"\n'
    ).encode()
    meta = parse_metadata(data)
    assert meta.serial == "9"
    assert meta.sampling_sec == 300
    assert meta.period_from == datetime(2026, 11, 10, 10, 0)


@pytest.mark.parametrize("sampling", ["", "x", "0"])
def test_invalid_sampling_is_none(sampling: str) -> None:
    data = f'"Serial Number","Product Name","From","To","Sampling"\n"9","M","","","{sampling}"\n'
    assert parse_metadata(data.encode()).sampling_sec is None


def test_missing_serial() -> None:
    with pytest.raises(MetadataError):
        parse_metadata(b'"Serial Number","Product Name"\n"","M"\n')
    with pytest.raises(MetadataError):
        parse_metadata(b'"Serial Number","Product Name"\n')


def test_infer_interval() -> None:
    t0 = datetime(2026, 11, 10)
    ts = [t0 + timedelta(minutes=2 * i) for i in range(10)] + [t0 + timedelta(minutes=60)]
    assert infer_interval_sec(ts + ts) == 120
    assert infer_interval_sec([t0]) is None
