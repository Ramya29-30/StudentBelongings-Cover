"""device identity verification: photo roles, identity runs, reviews, extraction cache, damage assessment runs

Revision ID: 0007
Revises: 0006

Backward compatible. Only adds tables and two columns with defaults to claim_images (plain ALTER TABLE ... ADD COLUMN on SQLite, for the reason given in 0006).
Existing claim photographs keep working: they become role "additional" (the old generic upload) and are never superseded. Nothing is dropped or rewritten.
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    sqlite = op.get_bind().dialect.name == "sqlite"
    if sqlite:
        op.execute("ALTER TABLE claim_images ADD COLUMN role VARCHAR(12) NOT NULL DEFAULT 'additional'")
        op.execute("ALTER TABLE claim_images ADD COLUMN superseded_at DATETIME")
        op.execute("ALTER TABLE claim_images ADD COLUMN superseded_reason VARCHAR(20) NOT NULL DEFAULT ''")
    else:
        op.add_column('claim_images', sa.Column('role', sa.String(length=12), server_default='additional', nullable=False))
        op.add_column('claim_images', sa.Column('superseded_at', sa.DateTime(), nullable=True))
        op.add_column('claim_images', sa.Column('superseded_reason', sa.String(length=20), server_default='', nullable=False))

    op.create_table('identity_extractions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('source', sa.String(length=14), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('prompt_version', sa.String(length=12), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('model', sa.String(length=80), nullable=False),
    sa.Column('result', sa.JSON(), nullable=False),
    sa.Column('serial_fingerprint', sa.String(length=16), server_default='', nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_identity_extractions_source_id'), 'identity_extractions', ['source_id'], unique=False)
    op.create_index(op.f('ix_identity_extractions_sha256'), 'identity_extractions', ['sha256'], unique=False)
    op.create_index(op.f('ix_identity_extractions_serial_fingerprint'), 'identity_extractions', ['serial_fingerprint'], unique=False)

    op.create_table('identity_verification_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('claim_id', sa.Integer(), nullable=False),
    sa.Column('asset_id', sa.Integer(), nullable=False),
    sa.Column('run', sa.Integer(), nullable=False),
    sa.Column('trigger', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=26), nullable=False),
    sa.Column('scenario', sa.String(length=40), nullable=False),
    sa.Column('confidence', sa.Numeric(precision=5, scale=3), nullable=True),
    sa.Column('damage_allowed', sa.Boolean(), nullable=False),
    sa.Column('image_refs', sa.JSON(), nullable=False),
    sa.Column('report', sa.JSON(), nullable=False),
    sa.Column('model_info', sa.JSON(), nullable=False),
    sa.Column('provider_calls', sa.Integer(), nullable=False),
    sa.Column('processing_ms', sa.Integer(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['asset_id'], ['assets.id'], ),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], ),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_identity_verification_runs_claim_id'), 'identity_verification_runs', ['claim_id'], unique=False)
    op.create_index(op.f('ix_identity_verification_runs_asset_id'), 'identity_verification_runs', ['asset_id'], unique=False)
    op.create_index(op.f('ix_identity_verification_runs_status'), 'identity_verification_runs', ['status'], unique=False)

    op.create_table('identity_reviews',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('claim_id', sa.Integer(), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('reviewer_id', sa.Integer(), nullable=False),
    sa.Column('decision', sa.String(length=20), nullable=False),
    sa.Column('note', sa.String(length=1000), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], ),
    sa.ForeignKeyConstraint(['reviewer_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['run_id'], ['identity_verification_runs.id'], ),
    sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_identity_reviews_claim_id'), 'identity_reviews', ['claim_id'], unique=False)
    op.create_index(op.f('ix_identity_reviews_run_id'), 'identity_reviews', ['run_id'], unique=False)

    op.create_table('damage_assessment_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('claim_id', sa.Integer(), nullable=False),
    sa.Column('identity_run_id', sa.Integer(), nullable=False),
    sa.Column('run', sa.Integer(), nullable=False),
    sa.Column('trigger', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('identity_basis', sa.String(length=30), nullable=False),
    sa.Column('result', sa.JSON(), nullable=False),
    sa.Column('model_info', sa.JSON(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['claim_id'], ['claims.id'], ),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.ForeignKeyConstraint(['identity_run_id'], ['identity_verification_runs.id'], ),
    sa.PrimaryKeyConstraint('id'))
    op.create_index(op.f('ix_damage_assessment_runs_claim_id'), 'damage_assessment_runs', ['claim_id'], unique=False)
    op.create_index(op.f('ix_damage_assessment_runs_identity_run_id'), 'damage_assessment_runs', ['identity_run_id'], unique=False)


def downgrade() -> None:
    op.drop_table('damage_assessment_runs')
    op.drop_table('identity_reviews')
    op.drop_table('identity_verification_runs')
    op.drop_table('identity_extractions')
    # SQLite cannot drop columns of a referenced table without a rebuild; on a populated SQLite database restore the pre-migration backup instead.
    with op.batch_alter_table('claim_images', schema=None) as batch_op:
        batch_op.drop_column('superseded_reason')
        batch_op.drop_column('superseded_at')
        batch_op.drop_column('role')
