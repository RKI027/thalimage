# Planned: image analysis (#126, #164)

None of this is built. Auto-tagging is #126 and the evaluation that
decided how to do it is #164; those backlog issues own the work, not
this file. There is no embedding, model or worker code in `src`. This
records the evaluation's outcomes, so an implementation starts from
them.

Measured on a copy of a library of 11,730 pictures, against graded pairs:
same picture (resize, re-encode), edit (crops of 5% and 10%, blur,
colour), re-render (same prompt and seed, another model), variation (same
prompt, another seed), and unrelated.

- **Embeddings would find edits; the perceptual hash stays as the
  fallback.** DINOv2 and SigLIP2 held every edit apart from every
  unrelated pair; the hash missed some 10% crops. The hash still decides
  edits during a scan, before the worker has seen the new picture, and
  near-duplicates where no worker runs. It pads the picture to a square
  instead of stretching it, and the #158 measurement for that is under
  *Identity* in [`design.md`](design.md); 16×16 hashes did worse than 8×8
  however the picture was fitted.
- **No model tells a re-render from a variation**: their distances
  overlap (DINOv2 medians 0.19 and 0.19). Near-duplicates are a
  threshold the user slides, with marks where edits and same-generation
  pictures fall for the model in use; past the edit mark, re-renders and
  variations come in together.
- **Groups would be formed by complete linkage**: every pair in a group
  would be within the threshold. Connected components chained 3,861
  pictures into one group; groups around a start depend on the order
  (36,209 pairs changed between newest and oldest first). The merge tree
  would be built once and the slider would only cut it. Today's grouping
  is around a start, not complete linkage (*Identity* in `design.md`).
- **The analysis image would be the original, decoded and shrunk to
  1280, sent losslessly**, not the WebP preview. Shrinking flipped 4-6 of
  8,465 pairs across the thresholds, as much as fp16 did; the lossy
  preview flipped 15-82. Sending it through the real transport has to be
  checked end to end against the in-memory image.
- **fp32, on CPU or GPU.** CPU and GPU agreed to 1e-6 with no flips, so
  the runtime would be recorded but not part of a vector's version. fp16
  moved distances by up to 0.005. On the CPU the evaluation took 0.6 s a
  picture for five models and the hashes.
- The primary embedding (DINOv2 or SigLIP2) is left to the decision
  gate of #164, with the tagging experiments.
