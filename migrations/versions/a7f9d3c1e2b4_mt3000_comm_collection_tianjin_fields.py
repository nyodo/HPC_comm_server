"""mt3000 comm collection tianjin fields

Revision ID: a7f9d3c1e2b4
Revises: 1b7c2f6b5a1d
Create Date: 2026-03-07

"""

from alembic import op
import sqlalchemy as sa


revision = "a7f9d3c1e2b4"
down_revision = "1b7c2f6b5a1d"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("mt3000_comm_collection", sa.Column("validation_report_json", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("script_mode", sa.String(length=32), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("generated_script", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("final_script", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("work_home", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("app_home", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("app_bin", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("input_file", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("mpi_lib", sa.String(length=32), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("threshold", sa.Integer(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("profile_source_path", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("profile_lib_path", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("stdout_path", sa.Text(), nullable=True))
    op.add_column("mt3000_comm_collection", sa.Column("stderr_path", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("mt3000_comm_collection", "stderr_path")
    op.drop_column("mt3000_comm_collection", "stdout_path")
    op.drop_column("mt3000_comm_collection", "profile_lib_path")
    op.drop_column("mt3000_comm_collection", "profile_source_path")
    op.drop_column("mt3000_comm_collection", "threshold")
    op.drop_column("mt3000_comm_collection", "mpi_lib")
    op.drop_column("mt3000_comm_collection", "input_file")
    op.drop_column("mt3000_comm_collection", "app_bin")
    op.drop_column("mt3000_comm_collection", "app_home")
    op.drop_column("mt3000_comm_collection", "work_home")
    op.drop_column("mt3000_comm_collection", "final_script")
    op.drop_column("mt3000_comm_collection", "generated_script")
    op.drop_column("mt3000_comm_collection", "script_mode")
    op.drop_column("mt3000_comm_collection", "validation_report_json")