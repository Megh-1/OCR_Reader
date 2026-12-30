# Full pages and partial uploads

In Advanced tools, open Templates and upload a sample image in the exact frame you expect to receive. Use the processed page picker for a rendered PDF.

1. Choose **Full page**, **Upper half**, **Lower half** or **Other crop** under Sample layout. Use a different template name for each layout, for example awb_full, awb_upper and awb_lower. Each has its own version history. Keep the same base schema and field IDs across layouts.
2. Draw at least two stable printed labels. Choose one near each end of the visible frame. Their centres must be separated vertically by at least 30% of the frame. Pick labels unique to the layout. Avoid changing text and repeated headings.
3. Draw only visible fields. Mark addresses as multiline. Test on sample shows possible growth. With TEMPLATE_ASSIGN=grow_digital, production scans use the plain box. Keep the amount in an adjacent cell outside the address box.
4. Save and choose that layout on upload. To create another layout upload a fresh sample and redraw. A subset of the same page made with the part-template tool still uses the original page coordinates.
5. On **Template: no match**, check the source. Resubmit with the correct saved template, create one from a new sample, or request the complete readable page. Never confirm a missing value from context.

## Matching and review

Explicit layouts compare the saved width/height before registration. The larger aspect ratio divided by the smaller must be at most 1.12. Matching also requires separated anchors after alignment. On failed explicit selections, orientation correction can retry right-angle turns on raster inputs and accepts only a unique successful retry. Native PDF text coordinates are left alone. A shape mismatch or failed anchors is recorded in template_hint.reason. Equal geometry and identical visible labels can still make two layouts indistinguishable.

A mismatch never supplies field boxes. Page readers are restricted to the requested IDs and all suggestions require review. An ungrounded answer on an explicit layout mismatch is cleared. With no reader, a blank review item is created per requested field. Cropped layouts cannot auto-approve. Standard anchor matching is unchanged. CHECK_PAGE_SHAPE=1 additionally checks older templates with a known physical ratio. It cannot supply missing anchors. Prefer saving an explicit full-page sample for the pilot.

Use a disposable test database and run python -m pytest tests/test_crop_layouts.py tests/test_template_preview.py tests/test_box_assign.py tests/test_review_evidence.py. The tests use generated pages and simulated page readers. Validate on approved representative samples before rollout. Record false matches and false rejections separately and inspect the review highlight over each target cell.
