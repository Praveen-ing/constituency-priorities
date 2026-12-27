"""Unit tests for all deterministic deficit calculators and pilot dataset loaders."""
from app.data.census_loader import get_ward_census_map
from app.data.udise_loader import get_ward_udise_map
from app.scoring.deficit_calculators import (
    education_deficit,
    electricity_deficit,
    generic_deficit,
    health_deficit,
    road_deficit,
    sanitation_deficit,
    water_deficit,
)


def test_education_deficit():
    assert education_deficit(400, 400, 0.0) == 0.0
    assert education_deficit(600, 400, 5.0) == 1.0  # 0.5 overcrowding + 0.5 distance
    assert education_deficit(100, 0, 0.0) == 1.0


def test_water_deficit():
    assert water_deficit(0, 1000) == 0.0
    assert water_deficit(250, 1000) == 0.25
    assert water_deficit(10, 0) == 0.5


def test_road_deficit():
    assert road_deficit(10, 2.0) == 1.0  # 5 complaints/km / 5 baseline
    assert road_deficit(5, 0.0) == 0.0


def test_health_deficit():
    assert health_deficit(5000, 5000, 0.0) == 0.0
    assert health_deficit(10000, 5000, 7.5) == 1.5  # 1.0 load + 0.5 distance
    assert health_deficit(5000, 0, 0.0) == 1.0


def test_sanitation_deficit():
    assert sanitation_deficit(300, 1000) == 0.3
    assert sanitation_deficit(10, 0) == 0.5


def test_electricity_deficit():
    assert electricity_deficit(100, 1000) == 0.1
    assert electricity_deficit(10, 0) == 0.5


def test_generic_deficit():
    assert generic_deficit(0.654321) == 0.6543


def test_pilot_csv_loaders():
    census = get_ward_census_map()
    udise = get_ward_udise_map()
    assert "rajapuram" in census
    assert census["old_city"]["total_population"] == 85000
    assert "rajapuram" in udise
    # rajapuram has two schools: 450+200=650 enrollment, 400+300=700 capacity
    assert udise["rajapuram"]["total_enrollment"] == 650
    assert udise["rajapuram"]["student_capacity"] == 700
