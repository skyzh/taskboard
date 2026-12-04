"""Add the optional short role to existing profiles."""

from alembic import op

from taskboard_server.migration_adapter import MigrationAdapter

revision = "0002_profile_short_role"
down_revision = "0001_profiles_baseline"
branch_labels = None
depends_on = None


def upgrade():
    MigrationAdapter(op.get_bind()).execute("ALTER TABLE board_principals ADD COLUMN short_role TEXT")
