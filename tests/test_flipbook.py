import pytest
import graphics.flipbook as mod

CASES = [
    ("fbk_page_time", (1,)),
    ("fbk_curve_rebuild", (1,)),
    ("fbk_atlas_generation", (1,)),
    ("fbk_instance_reset", (1,)),
    ("fbk_shutter_clock", (1,)),
    ("fbk_page_replay", (1,)),
    ("load_flipbook", (1,)),
    ("build_flipbook", (1,)),
    ("decode_flipbook", (1,)),
    ("validate_flipbook", (1,)),
    ("metrics_flipbook", (1,)),
    ("audit_flipbook", (1,)),
    ("fallback_flipbook", (1,)),
    ("determinism_flipbook", (1,)),
    ("render_flipbook", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
