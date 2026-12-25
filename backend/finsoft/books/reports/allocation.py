from collections import defaultdict
from decimal import Decimal

from ..taxonomy import ALLOCATION_BUCKETS, ASSET_CLASSES
from .base import parts, report

PROPERTY_CLASSES = {"property": "real_estate", "gold": "gold"}   # account kind → asset class; any other property is other_property


def property_kind(ctx, account, placement):
    """The kind of the property an account is (a secured loan: the property it is secured by)."""
    held = ctx.accounts.get(placement.secures) if placement.secures else account
    return held["kind"] if held else None


def asset_class(ctx, account, placement, holding):
    """Asset class of one holding of an account (see ``ASSET_CLASSES``); property is real estate, gold (coins and bars
    held as property) or other property."""
    cls = ctx.classifier.holding_class(placement, holding)
    if cls == "property":
        cls = PROPERTY_CLASSES.get(property_kind(ctx, account, placement), "other_property")
    return cls


@report
class AssetsByBucket:
    id = "assets-by-bucket"
    title = "Assets by group"

    def build(self, ctx):
        """Liquid assets (cash, crypto and investments less credit card and other unsecured debt), real estate
        equity (real estate less the loans secured by it), other property (vehicles, gold, companies owned, equipment…, less
        their loans) and retirement accounts."""
        rows = defaultdict(Decimal)
        for account in ctx.primary:
            value = ctx.current[account["id"]].value
            if value is not None:
                placement = ctx.placements[account["id"]]
                rows[ctx.classifier.bucket(placement, property_kind(ctx, account, placement))] += value
        return parts(ctx, rows, ALLOCATION_BUCKETS)


@report
class AssetsByClass:
    id = "assets-by-class"
    title = "Assets by class"

    def build(self, ctx):
        """What is held, wherever it is held: cash (net of credit card and unsecured debt), stocks, crypto
        (including crypto ETFs), gold (gold ETFs and gold coins or bars held as property), startups, art, and property as
        equity — real estate and other property (vehicles, companies owned…), each less the loans secured by it. The classes add up to net worth."""
        rows = defaultdict(Decimal)
        for account in ctx.primary:
            placement = ctx.placements[account["id"]]
            for h in ctx.holdings(account["id"]):
                if h.value is not None:
                    rows[asset_class(ctx, account, placement, h)] += h.value
        return parts(ctx, rows, ASSET_CLASSES)
