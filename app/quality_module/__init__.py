"""Hard-QC sidecar framework for dataset runs.

The QC module writes conservative sidecar files only. It does not edit the
dataset index or make unvalidated scientific quality claims.
"""

from .qc_run_builder import refresh_qc_for_dataset
from .qc_sidecar import build_qc_output_paths
from .post_commit_listener import QcPostCommitListener

__all__ = ["refresh_qc_for_dataset", "build_qc_output_paths", "QcPostCommitListener"]
