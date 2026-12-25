"""Report registry. A report turns a book's context into chart-ready data.

Add a report by writing a module with a ``@report`` decorated class (``id``, ``title``,
``build(ctx, **params)``) and importing it below. The browser asks for reports by id."""

from .base import REPORTS, report  # noqa: F401
from . import allocation, cash_flow, changes, net_worth  # noqa: F401  (registers the reports)
