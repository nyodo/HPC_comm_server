from datetime import datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(255), nullable=False)
    password = db.Column(db.String(255), nullable=False)
    tel = db.Column(db.String(255))
    name = db.Column(db.String(255))
    is_admin = db.Column(db.Boolean, default=False)
    created_time = db.Column(db.DateTime, default=datetime.now)


class Dcu(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    file_id = db.Column(db.Integer)
    text = db.Column(db.Text, nullable=False)
    analysis = db.Column(db.Text, nullable=False)
    improve = db.Column(db.Text, nullable=False)
    created_time = db.Column(db.DateTime, default=datetime.now)
    # 定义与 User 表的关系
    user = db.relationship('User', backref=db.backref('dcus', lazy=True))


class File(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    server_filename = db.Column(db.String(255), nullable=False)
    created_time = db.Column(db.DateTime, default=datetime.now)


class Mt3000CommCollection(db.Model):
    """MT3000 通信采集任务记录（1条=1次采集/归档）。"""

    collection_id = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)

    name = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(32), nullable=False, default="submitted")
    error_message = db.Column(db.Text, nullable=True)

    # 采集配置（用于复现）
    config_json = db.Column(db.Text, nullable=True)
    validation_report_json = db.Column(db.Text, nullable=True)
    script_mode = db.Column(db.String(32), nullable=True)
    generated_script = db.Column(db.Text, nullable=True)
    final_script = db.Column(db.Text, nullable=True)

    # 规模信息
    node_num = db.Column(db.Integer, nullable=True)
    proc_num = db.Column(db.Integer, nullable=True)
    ntasks_per_node = db.Column(db.Integer, nullable=True)
    partition = db.Column(db.String(64), nullable=True)
    work_home = db.Column(db.Text, nullable=True)
    app_home = db.Column(db.Text, nullable=True)
    app_bin = db.Column(db.Text, nullable=True)
    input_file = db.Column(db.Text, nullable=True)
    mpi_lib = db.Column(db.String(32), nullable=True)
    threshold = db.Column(db.Integer, nullable=True)
    profile_source_path = db.Column(db.Text, nullable=True)
    profile_lib_path = db.Column(db.Text, nullable=True)
    stdout_path = db.Column(db.Text, nullable=True)
    stderr_path = db.Column(db.Text, nullable=True)

    # Slurm / 远端路径
    slurm_job_id = db.Column(db.String(64), nullable=True)
    remote_work_dir = db.Column(db.Text, nullable=True)
    remote_stdout_path = db.Column(db.Text, nullable=True)
    remote_stderr_path = db.Column(db.Text, nullable=True)
    remote_intercept_log_path = db.Column(db.Text, nullable=True)
    archive_name = db.Column(db.String(255), nullable=True)

    # 归档（后端保存的输入包）
    local_archive_path = db.Column(db.Text, nullable=True)
    archive_size_bytes = db.Column(db.Integer, nullable=True)
    archive_sha256 = db.Column(db.String(128), nullable=True)

    # 摘要指标（第一版只保留 outline 的最大值）
    max_of_rank_max_comm_time_s = db.Column(db.Float, nullable=True)
    rank_of_max = db.Column(db.Integer, nullable=True)

    created_time = db.Column(db.DateTime, default=datetime.now)
    start_time = db.Column(db.DateTime, nullable=True)
    end_time = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', backref=db.backref('mt3000_comm_collections', lazy=True))