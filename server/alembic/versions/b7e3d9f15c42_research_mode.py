"""研报生成模式：research_reports.mode（ai / data）

Revision ID: b7e3d9f15c42
Revises: a2d6f8c03e51
Create Date: 2026-12-01 10:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7e3d9f15c42'
down_revision: Union[str, None] = 'a2d6f8c03e51'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('research_reports')}
    if 'mode' not in cols:
        op.add_column('research_reports', sa.Column('mode', sa.String(8), nullable=False, server_default='ai'))


def downgrade() -> None:
    op.drop_column('research_reports', 'mode')
