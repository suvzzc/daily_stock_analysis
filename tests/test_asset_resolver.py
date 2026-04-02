from data_provider.asset_resolver import resolve_asset


def test_resolve_asset_default_6_digit_is_stock():
    r = resolve_asset("001400")
    assert r.asset_type == "stock"
    assert r.code


def test_resolve_asset_forced_fund_prefix():
    r = resolve_asset("基金:001400")
    assert r.asset_type == "fund"
    assert r.code == "001400"


def test_resolve_asset_forced_stock_prefix():
    r = resolve_asset("股票:001400")
    assert r.asset_type == "stock"
    assert r.code

