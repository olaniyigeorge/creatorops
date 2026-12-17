"""google calendar sync

Revision ID: d4a8e2f1c3b5
Revises: c1f0a7d3b9e4
Create Date: 2026-12-17 09:45:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = 'd4a8e2f1c3b5'
down_revision = 'c1f0a7d3b9e4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('workspaces', sa.Column('google_calendar_token', sa.Text(), nullable=True))
    op.add_column('workspaces', sa.Column('google_calendar_email', sa.String(length=320), nullable=True))


def downgrade() -> None:
    op.drop_column('workspaces', 'google_calendar_email')
    op.drop_column('workspaces', 'google_calendar_token')
