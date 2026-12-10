"""Synthetic GUI contract scenarios, built only with the engine's own operations.

The real application serves and operates these private profiles. This module has
no production consumer and supplies no alternative HTTP or accounting engine.
"""
from dataclasses import replace
from pathlib import Path

from pecunia import ledger, plans, profiles, session, settings, storage

PASSWORD = "Synthetic-Contract-Password!42"
SCENARIOS = (
    "journal-plain", "journal-protected",
    "empty", "plain", "protected", "multiple", "profile-problems",
    "transfers", "transfer-link", "imports", "forecasts", "forecast-transfers",
    "no-movements", "large", "products",
)


def prepare(directory: Path, scenario: str, language: str, theme: str) -> None:
    """Initialize a newly allocated, empty synthetic instance; never reuse user data."""
    if scenario not in SCENARIOS or (directory.exists() and any(directory.iterdir())):
        raise ValueError("GUI scenarios require a new empty synthetic directory")
    if scenario.startswith("journal-"):
        from tests.test_backup import checkpoint, stop_child
        from tests.test_storage_recovery import start_child
        protected = scenario == "journal-protected"
        prepare(directory, "protected" if protected else "plain", language, theme)
        with profiles.acquire_instance_lock(directory) as lock:
            profile = profiles.list_profiles(lock)[0]
        child = start_child("cold-before-flush", directory, profile.id, password=PASSWORD if protected else "")
        try:
            checkpoint(child, "COLD-READY")
            child.terminate();child.wait(timeout=30)
            assert child.returncode != 0
        finally:
            stop_child(child)
        return
    with profiles.acquire_instance_lock(directory) as lock:
        # This setup manager ends before app.run creates the sole runtime manager.
        manager = session.SessionManager(lock)
        try:
            manager.save_public_preferences(theme, language)
        finally:
            manager.shutdown()
        if scenario == "empty":
            return
        protected = scenario == "protected"
        primary = profiles.create_profile(lock, "Bruno" if protected else "Alba", PASSWORD if protected else None, "CHF" if protected else "EUR")
        connection = profiles.open_profile(lock, primary.id, PASSWORD if protected else None)
        try:
            checking = settings.ProductInput(name="Synthetic Checking", type="checking", opening_date="2026-01-01", opening_balance_minor=10000, savings_mode="percentage", savings_bps=3000)
            card = settings.ProductInput(name="Synthetic Card", type="prepaid_card")
            wallet = settings.ProductInput(name="Synthetic Wallet", type="wallet", savings_mode="fixed", savings_fixed_minor=3000)
            cash = settings.ProductInput(name="Synthetic Cash", type="cash")
            layout = settings.ProductLayout(groups=[settings.GroupInput(name="Synthetic Group A", products=[checking, card, wallet]), settings.GroupInput(name="Synthetic Group B", products=[])],
                                            ungrouped_products=[cash], ungrouped_position=2)
            if scenario == "products":
                # Keep the scenario's product names and order, created through the real engine (real ids and writes).
                checking = replace(checking, name="Conto corrente")
                card = replace(card, name="Carta prepagata")
                wallet = replace(wallet, name="Portafoglio digitale")
                cash = replace(cash, name="Contanti")
                layout = settings.ProductLayout(groups=[settings.GroupInput(name="Quotidiano", products=[checking, card, wallet])],
                                                ungrouped_products=[cash], ungrouped_position=1)
            settings.save_settings(connection, 0, product_layout=layout, categories=[settings.CategoryInput(name="Synthetic Category"), settings.CategoryInput(name="Synthetic Salary")])
            snapshot = settings.read_settings(connection)
            account, prepaid, purse = snapshot.product_layout.groups[0].products
            cash = snapshot.product_layout.ungrouped_products[0]
            category = next(item.id for item in snapshot.categories if item.name == "Synthetic Category")
            if scenario != "no-movements":
                income = ledger.save_movement(connection, storage.read_revision(connection), product_id=account.id,
                                              kind="income", amount_minor=200001, date="2026-11-01",
                                              description="Synthetic Income")
                ledger.save_movement(connection, storage.read_revision(connection), product_id=account.id,
                                     kind="expense", amount_minor=10000, date="2026-11-02",
                                     description="Synthetic Expense <img src=x onerror=alert(1)>", category_id=category,
                                     deduction_minor=5000)
                ledger.save_transfer(connection, storage.read_revision(connection), from_product_id=account.id,
                                     to_product_id=prepaid.id, amount_minor=50000, date="2026-11-03",
                                     description="Synthetic Transfer")
                ledger.save_movement(connection, storage.read_revision(connection), product_id=prepaid.id,
                                     kind="expense", amount_minor=90000, date="2026-11-04",
                                     description="Synthetic Card Expense", category_id=category)
                ledger.save_movement(connection, storage.read_revision(connection), product_id=cash.id, kind="income", amount_minor=50000, date="2026-11-05", description="Synthetic Cash Income")
                ledger.save_movement(connection, storage.read_revision(connection), product_id=cash.id, kind="expense",
                                     amount_minor=2000, date="2026-11-06", description="Synthetic Cash Expense",
                                     category_id=category)
                ledger.save_movement(connection, storage.read_revision(connection), product_id=purse.id, kind="income", amount_minor=101, date="2026-11-07", description="Synthetic Wallet Income")
                plans.save_plan(connection, storage.read_revision(connection), product_id=account.id, kind="expense", amount_minor=-2500, date="2026-12-15", description="Synthetic Pending")
                plans.save_plan(connection, storage.read_revision(connection), product_id=account.id, kind="expense", amount_minor=-500, date="2026-11-01", description="Synthetic Overdue")
                matched = plans.save_plan(connection, storage.read_revision(connection), product_id=account.id, kind="income", amount_minor=200001, date="2026-11-01", description="Synthetic Matched")
                plans.match_plan(connection, storage.read_revision(connection), planned_id=matched.id, transaction_id=income.id, accept_differences=False)
            if scenario == "large":
                for index in range(205):
                    ledger.save_movement(connection, storage.read_revision(connection), product_id=account.id, kind="income", amount_minor=1, date="2026-11-20", description=f"Synthetic Page {index:03}")
        finally:
            connection.close()
        if scenario == "multiple":
            profiles.create_profile(lock, "Bruno", PASSWORD, "CHF")
        if scenario == "profile-problems":
            missing = profiles.create_profile(lock, "Carla", None, "EUR")
            # Only this newly created synthetic database is removed, to show an unavailable profile.
            (lock.profiles_dir / (missing.id + ".db")).unlink()
