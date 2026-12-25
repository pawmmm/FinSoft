"""Payees: who an entry paid or was paid by, named one way (docs/payees.md). The registry is read here; it is written
through ``ledger.store.Payees``; ``resolve`` says which payee a source's wording means."""

from .resolve import Alias, Resolution, clean, name_norms, no_payee, norm, resolve, strip_processor, suggest_name


class Registry:
    """The payees not merged away and their aliases, read once for many resolutions."""

    def __init__(self, db):
        self.names = {r["name"].lower(): r["id"] for r in db.execute("SELECT id, name FROM payees WHERE merged_into IS NULL")}
        self.display = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM payees WHERE merged_into IS NULL")}
        self.norms = name_norms(self.names)
        self.aliases = [Alias(r["payee_id"], r["kind"], r["pattern"], r["memo"])
                        for r in db.execute("SELECT payee_id, kind, pattern, memo FROM payee_aliases")]

    def resolve(self, description, merchant_name=None, merchant_entity_id=None, institution=None):
        return resolve(description, self.aliases, self.names, merchant_name, merchant_entity_id, institution, self.norms)

    def patterns(self, payee_id):
        """The payee's text aliases."""
        return [a.pattern for a in self.aliases if a.payee_id == payee_id and a.kind == "text"]


__all__ = ["Alias", "Registry", "Resolution", "clean", "no_payee", "norm", "resolve", "strip_processor", "suggest_name"]
