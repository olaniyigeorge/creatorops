"""youtube publish oauth

Revision ID: e7c2b9a4d6f1
Revises: d4a8e2f1c3b5
Create Date: 2026-12-17 11:50:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = 'e7c2b9a4d6f1'
down_revision = 'd4a8e2f1c3b5'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('workspaces', sa.Column('youtube_token', sa.Text(), nullable=True))
    op.add_column('workspaces', sa.Column('youtube_channel_title', sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column('workspaces', 'youtube_channel_title')
    op.drop_column('workspaces', 'youtube_token')
