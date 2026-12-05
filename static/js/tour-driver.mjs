/* driver.js keeps the rendered popover until the next step renders, so a
   restart that only swaps the steps leaves an orphaned window - and a second
   copy of its "don't show again" checkbox - behind. */
export function restartTour(driver, steps, startIndex = 0) {
  if (driver.isActive()) {
    driver.destroy();
  }
  driver.setSteps(steps);
  driver.drive(startIndex);
}

/* Pick the nearest still-available step in the requested direction, so a step
   whose target disappeared can be skipped instead of highlighting nothing.
   The step at `index` is unavailable by definition here, which is what asks
   for a replacement. */
export function pickResumeStep(steps, index, direction, isAvailable) {
  const kept = [];
  steps.forEach((step, position) => {
    if (position !== index && isAvailable(step)) {
      kept.push({ step, position });
    }
  });

  if (kept.length === 0) {
    return null;
  }

  const forward = kept.find((item) => item.position > index);
  const backward = [...kept].reverse().find((item) => item.position < index);
  const chosen = direction > 0 ? forward || backward : backward || forward;

  return {
    steps: kept.map((item) => item.step),
    index: kept.indexOf(chosen),
  };
}
