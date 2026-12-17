# Source Use Policy

1. **Public technical citations only.** Every entry in `library/manifest.json` must be a public paper, official documentation page, open-source repository, or public engineering talk/post.
2. **Never commit proprietary or redistributed third-party text.** Summarize mechanics and cite URLs; do not mirror copyrighted books or paywalled transcripts into tracked files. Machine-local transcripts or private architecture notes belong exclusively in git-ignored `local/`.
3. **Preserve verification boundaries.** Never upgrade a secondary `[S]` or unverified `[GAP]` claim into a primary `[P]` fact without reading the primary source or measuring it directly on a reproducible harness.
4. **Separate measured target data from literature baselines.** Literature numbers (such as Silesia compression throughput or BigTable tail hedging) justify a *hypothesis*, never a *claimed speedup* on a target system.
