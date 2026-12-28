# Extract selected fields from a batch

1. In Advanced tools → Templates, draw one field and a printed anchor on a sample. Alternatively open a saved template and choose **New template from some of these fields**. Select the fields to keep and use a new name.
2. Check the anchors and boxes with **Test on sample**, then save. A standalone derived field uses its source box and pattern. Its source is not added to the output.
3. Choose the saved template on the batch upload screen. Automatic detection has no user selection. The worker uses the version current at submission for every page and retry.
4. In Review, check the selected fields. Strict export holds unverified values as null. An individual correction is stored with `verified_by=person` and exported as `status=confirmed`.

## Operation

Run `alembic upgrade head` before restarting workers. Migration 0014 adds a nullable batch template version. Older queued batches still resolve their hint at processing time.

For a chosen one-field or part template, or one missing fields from its base reader schema, a failed layout match still uses only the requested fields. Page readers can see the whole page for context. They receive a restricted list of output keys. Mismatched boxes never supply evidence. If page AI is unavailable or disabled, each requested field goes to manual review blank. The worker cannot switch to an unrelated template.

Matching layouts retain the normal box reader by default. Set `SELECTIVE_PAGE_READER=1` on API and workers to include page readers on matching selections in page-first mode. Keep this off for the pilot until measured. Selective page predictions require review even when the readers agree. The template-only path keeps its existing single-reader protections.

This feature limits extracted fields, review items and export keys. The source document and page evidence remain visible to authorized reviewers. A cropped layout still needs its own sample and anchors.
