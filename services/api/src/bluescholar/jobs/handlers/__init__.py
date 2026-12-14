"""Importing this package registers every job handler with jobs.registry."""

from bluescholar.jobs.handlers import (  # noqa: F401
    build_export,
    compute_attainment,
    draft_rubric,
    extract_paper,
    generate_booklets,
    grade_answer,
    identify_pages,
    import_accreditation,
    import_external_marks,
    import_roster,
    rasterize_batch,
    segment_script,
)
