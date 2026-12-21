import asyncio

import asyncpg
from alembic import command

from tests.conftest import alembic_config

TENANT_TABLES = {"documents", "analyses", "document_chunks", "chat_messages"}


def fetch(url: str, query: str) -> list[asyncpg.Record]:
    async def _fetch() -> list[asyncpg.Record]:
        connection = await asyncpg.connect(url)
        try:
            return list(await connection.fetch(query))
        finally:
            await connection.close()

    return asyncio.run(_fetch())


def test_upgrade_downgrade_upgrade_round_trip(empty_database_url: str) -> None:
    config = alembic_config(empty_database_url)

    command.upgrade(config, "head")
    command.downgrade(config, "base")
    remaining = fetch(
        empty_database_url,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename <> 'alembic_version'",
    )
    assert remaining == []
    command.upgrade(config, "head")


def test_rls_enabled_with_policy_on_every_tenant_table(migrated_database_url: str) -> None:
    rows = fetch(
        migrated_database_url,
        "SELECT relname, relrowsecurity FROM pg_class "
        "WHERE relname = ANY(ARRAY['documents','analyses','document_chunks','chat_messages'])",
    )
    assert {r["relname"]: r["relrowsecurity"] for r in rows} == dict.fromkeys(TENANT_TABLES, True)

    policies = fetch(migrated_database_url, "SELECT tablename FROM pg_policies")
    assert {p["tablename"] for p in policies} == TENANT_TABLES


def test_users_table_has_no_tenant_grants(migrated_database_url: str) -> None:
    grants = fetch(
        migrated_database_url,
        "SELECT table_name FROM information_schema.role_table_grants WHERE grantee = 'app_tenant'",
    )
    assert {g["table_name"] for g in grants} == TENANT_TABLES
