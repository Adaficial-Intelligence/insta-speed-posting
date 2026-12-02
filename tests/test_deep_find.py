from api import canva_client as cc


def test_deep_find_top_level_key():
    assert cc.deep_find({"asset_id": "abc123"}, ["asset_id", "assetId", "id"]) == "abc123"


def test_deep_find_first_key_wins():
    assert cc.deep_find({"assetId": "a", "id": "b"}, ["assetId", "id"]) == "a"


def test_deep_find_nested_dict():
    obj = {"data": {"asset": {"id": "xyz"}}}
    assert cc.deep_find(obj, ["asset_id", "id"]) == "xyz"


def test_deep_find_list_of_dicts():
    obj = [{"nope": 1}, {"id": "in-list"}]
    assert cc.deep_find(obj, ["id"]) == "in-list"


def test_deep_find_missing_returns_none():
    assert cc.deep_find({"a": {"b": 1}}, ["x", "y"]) is None
