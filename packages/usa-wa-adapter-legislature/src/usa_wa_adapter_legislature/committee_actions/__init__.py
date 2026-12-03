"""WSL ``CommitteeActionService`` Phase A (#649): executive-action signatures into the raw store.

``passes`` holds the shared passes (the bill lists, the per-bill pulls, the nightly window);
``raw_backfill`` is the resumable one-shot that covers the closed bienniums from the 2003-04 floor.
``officers`` reads a signer's title (#650); the staging parse lives in the pipeline.
"""
