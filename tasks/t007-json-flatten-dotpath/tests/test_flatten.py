from flatten import flatten_json, unflatten_json


def test_01_empty_dict():
    assert flatten_json({}) == {}
    assert unflatten_json({}) == {}


def test_02_flat_dict_passthrough():
    src = {"a": 1, "b": "hi", "c": True, "d": None}
    assert flatten_json(src) == src
    assert unflatten_json(src) == src


def test_03_nested_dicts():
    src = {"user": {"profile": {"name": "Alice", "age": 30}}}
    assert flatten_json(src) == {"user.profile.name": "Alice", "user.profile.age": 30}
    assert unflatten_json(flatten_json(src)) == src


def test_04_list_indices():
    src = {"items": [{"id": 1}, {"id": 2}]}
    assert flatten_json(src) == {"items.0.id": 1, "items.1.id": 2}
    assert unflatten_json(flatten_json(src)) == src


def test_05_scalar_list():
    src = {"ports": [80, 443, 8080]}
    assert flatten_json(src) == {"ports.0": 80, "ports.1": 443, "ports.2": 8080}
    assert unflatten_json(flatten_json(src)) == src


def test_06_empty_nested_containers_preserved():
    src = {"meta": {}, "tags": [], "ok": True}
    flat = flatten_json(src)
    assert flat == {"meta": {}, "tags": [], "ok": True}
    assert unflatten_json(flat) == src


def test_07_custom_separator():
    src = {"a": {"b": [10, 20]}}
    flat = flatten_json(src, sep="/")
    assert flat == {"a/b/0": 10, "a/b/1": 20}
    assert unflatten_json(flat, sep="/") == src


def test_08_nested_lists_2d():
    src = {"matrix": [[1, 2], [3, 4]]}
    flat = flatten_json(src)
    assert flat == {"matrix.0.0": 1, "matrix.0.1": 2, "matrix.1.0": 3, "matrix.1.1": 4}
    assert unflatten_json(flat) == src


def test_09_float_and_zero_false_preserved():
    src = {"metrics": {"zero": 0, "flag": False, "ratio": 0.25}}
    flat = flatten_json(src)
    assert flat == {"metrics.zero": 0, "metrics.flag": False, "metrics.ratio": 0.25}
    restored = unflatten_json(flat)
    assert restored == src
    assert restored["metrics"]["flag"] is False


def test_10_out_of_order_list_keys_unflatten():
    flat = {"arr.2": "c", "arr.0": "a", "arr.1": "b"}
    assert unflatten_json(flat) == {"arr": ["a", "b", "c"]}


def test_11_deep_hierarchy_5_levels():
    src = {"l1": {"l2": {"l3": {"l4": {"l5": "deep"}}}}}
    flat = flatten_json(src)
    assert flat == {"l1.l2.l3.l4.l5": "deep"}
    assert unflatten_json(flat) == src


def test_12_mixed_list_elements():
    src = {"mix": ["x", {"k": "v"}, None]}
    flat = flatten_json(src)
    assert flat == {"mix.0": "x", "mix.1.k": "v", "mix.2": None}
    assert unflatten_json(flat) == src


def test_13_does_not_mutate_input():
    src = {"a": {"b": [1, 2]}}
    _ = flatten_json(src)
    assert src == {"a": {"b": [1, 2]}}


def test_14_double_digit_indices():
    src = {"nums": list(range(12))}
    flat = flatten_json(src)
    assert flat["nums.11"] == 11
    assert unflatten_json(flat) == src


def test_15_none_scalar_preserved():
    src = {"cfg": {"timeout": None, "retries": 3}}
    flat = flatten_json(src)
    assert flat == {"cfg.timeout": None, "cfg.retries": 3}
    assert unflatten_json(flat) == src
