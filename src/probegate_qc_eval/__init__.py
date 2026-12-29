"""Standalone functional Dialog and Playwright Web QA package for QC Chat Assistant."""

from probegate_qc_eval.dialog_eval import run_qc_dialog_case
from probegate_qc_eval.web_eval import run_qc_web_case

__all__ = ["run_qc_dialog_case", "run_qc_web_case"]
