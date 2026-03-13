"""mt3000 comm collection

Revision ID: 1b7c2f6b5a1d
Revises: df93ccb68a4c
Create Date: 2026-02-24

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "1b7c2f6b5a1d"
down_revision = "df93ccb68a4c"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mt3000_comm_collection",
        sa.Column("collection_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("config_json", sa.Text(), nullable=True),
        sa.Column("node_num", sa.Integer(), nullable=True),
        sa.Column("proc_num", sa.Integer(), nullable=True),
        sa.Column("ntasks_per_node", sa.Integer(), nullable=True),
        sa.Column("partition", sa.String(length=64), nullable=True),
        sa.Column("slurm_job_id", sa.String(length=64), nullable=True),
        sa.Column("remote_work_dir", sa.Text(), nullable=True),
        sa.Column("remote_stdout_path", sa.Text(), nullable=True),
        sa.Column("remote_stderr_path", sa.Text(), nullable=True),
        sa.Column("remote_intercept_log_path", sa.Text(), nullable=True),
        sa.Column("archive_name", sa.String(length=255), nullable=True),
        sa.Column("local_archive_path", sa.Text(), nullable=True),
        sa.Column("archive_size_bytes", sa.Integer(), nullable=True),
        sa.Column("archive_sha256", sa.String(length=128), nullable=True),
        sa.Column("max_of_rank_max_comm_time_s", sa.Float(), nullable=True),
        sa.Column("rank_of_max", sa.Integer(), nullable=True),
        sa.Column("created_time", sa.DateTime(), nullable=True),
        sa.Column("start_time", sa.DateTime(), nullable=True),
        sa.Column("end_time", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("collection_id"),
    )


def downgrade():
    op.drop_table("mt3000_comm_collection")
