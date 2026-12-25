"""What the owner answers at set-up. Only a name is required. No field takes a secret: API keys go to the secret store
through ``finsoft keys`` or the Sources page, passwords through ``finsoft user``."""

import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from .starter import ACCOUNT_KINDS


def _tidy(value):
    return " ".join(value.split()) if isinstance(value, str) else value


Name = Annotated[str, BeforeValidator(_tidy), Field(min_length=1, max_length=80)]


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AccountAnswer(Answers):
    name: Name = Field(description="What you call the account, e.g. Everyday checking")
    kind: Literal[tuple(ACCOUNT_KINDS)] = Field(description="What it is")
    balance: str | None = Field(None, pattern=r"^-?\d{1,12}(\.\d{1,2})?$", description=(
        "Optional: its balance in US dollars as a string, e.g. \"1250.00\"; for a card or a loan, what is owed, as a positive amount. "
        "Leave it out for an account you will connect: FinSoft works the opening balance out from the bank's figures"))
    as_of: str | None = Field(None, description="Optional: the day of that balance, YYYY-MM-DD (default: today)")

    @field_validator("as_of")
    @classmethod
    def _day(cls, value):
        if value is not None and (not re.fullmatch(r"\d{4}-\d\d-\d\d", value) or not _real_day(value)):
            raise ValueError("must be a real day, YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def _balance_day(self):
        if self.as_of and self.balance is None:
            raise ValueError("a day needs a balance")
        return self


def _real_day(value):
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


class CompanyAnswer(Answers):
    name: Name = Field(description="The company's name")
    kind: Literal["company", "s_corp"] = Field("company", description="s_corp for an S corporation, else company")
    basis: Literal["cash", "accrual"] = Field("cash", description="How its books are kept; most small companies use cash")
    fiscal_year_start: str = Field("01-01", pattern=r"^\d\d-\d\d$", description="First day of its fiscal year, MM-DD")
    ownership_percent: str = Field("100", pattern=r"^\d{1,3}(\.\d{1,6})?$", description=(
        "Your share of the company, \"0\" to \"100\": that share of its net worth shows in your personal net worth. "
        "\"0\" keeps it out"))
    starter_categories: bool = Field(True, description="Start with common income and expense categories")
    accounts: list[AccountAnswer] = Field(default_factory=list, max_length=50)

    @field_validator("fiscal_year_start")
    @classmethod
    def _fiscal(cls, value):
        if not _real_day("2001-" + value):
            raise ValueError("must be a real day, MM-DD")
        return value

    @field_validator("ownership_percent")
    @classmethod
    def _share(cls, value):
        if Decimal(value) > 100:
            raise ValueError("must be 0 to 100")
        return value


class SetupAnswers(Answers):
    name: Name = Field(description="Whose personal books these are: a person or a household, e.g. Sam Example")
    book_name: Name = Field("Personal", description="What the personal book is called")
    starter_categories: bool = Field(True, description="Start with common income and expense categories")
    accounts: list[AccountAnswer] = Field(default_factory=list, max_length=50)
    companies: list[CompanyAnswer] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _distinct(self):
        for what, names in [("company", [c.name for c in self.companies]), ("account", [a.name for a in self.accounts]),
                            *(("account of " + c.name, [a.name for a in c.accounts]) for c in self.companies)]:
            seen = set()
            for name in names:
                if name.casefold() in seen:
                    raise ValueError(f"two entries for the {what} {name}: give each its own name")
                seen.add(name.casefold())
        return self


def parse(data):
    """``SetupAnswers`` from plain data; ValueError with every problem, naming fields but never echoing values."""
    try:
        return SetupAnswers.model_validate(data)
    except ValidationError as error:
        lines = []
        for e in error.errors(include_url=False, include_input=False):
            where = ".".join(str(p) for p in e["loc"]) or "answers"
            lines.append(f"{where}: {e['msg'].removeprefix('Value error, ')}")
        raise ValueError("; ".join(lines)) from None


EXAMPLE = {
    "name": "Sam Example",
    "accounts": [
        {"name": "Everyday checking", "kind": "bank"},
        {"name": "Cash", "kind": "cash", "balance": "120.00"},
    ],
    "companies": [
        {"name": "Example Studio LLC", "kind": "company", "basis": "cash", "fiscal_year_start": "01-01", "ownership_percent": "100",
         "accounts": [{"name": "Business checking", "kind": "bank"}]},
    ],
}
