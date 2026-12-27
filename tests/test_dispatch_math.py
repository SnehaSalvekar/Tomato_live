from app.dispatch import distance_km


def test_distance_same_point_is_zero():
    assert distance_km(22.7196, 75.8577, 22.7196, 75.8577) == 0


def test_distance_is_symmetric_and_positive():
    forward = distance_km(22.7196, 75.8577, 22.7500, 75.8800)
    backward = distance_km(22.7500, 75.8800, 22.7196, 75.8577)
    assert forward > 0
    assert abs(forward - backward) < 1e-9
