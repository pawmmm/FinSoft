"""What an agent can be allowed to do, in the words the approval page shows."""

SCOPES = {
    "property:read": "See property accounts (real estate, vehicles, gold) and their values",
    "property:write": "Record new values for property accounts",
    "purchases:write": "Submit purchases and see how they matched your card charges",
    "books:read": "Read the books: accounts and balances, transactions, statements, questions and the change history",
    "questions:write": "Answer questions, as on the Questions page",
    "entries:write": "Post, void and correct transactions (journal entries); re-identify crypto lots",
    "accounts:write": "Add accounts and categories, rename them, make them inactive, set where they show on statements",
    "reconcile:write": "Reconcile accounts against statements",
    "periods:write": "Close filed years (only you can reopen one, in FinSoft)",
}
