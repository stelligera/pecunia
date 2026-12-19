'use strict';

// Match only the component whose paint/geometry is about to be asserted. Native Playwright polling disposes
// its browser-side task on timeout; an unrelated loader or scroll timeline is never a completion dependency.
async function settleMotion(page, selector = 'dialog.dialog-shell') {
  await page.waitForFunction(selector => {
    return [...document.querySelectorAll(selector)].every(element =>
      element.getAnimations({subtree:true}).every(animation => {
        const timing = animation.effect?.getComputedTiming();
        const relevant = animation.timeline instanceof DocumentTimeline &&
          Number.isFinite(timing?.endTime) && animation.playState === 'running';
        return !relevant;
      }));
  }, selector, {timeout:5000}); // Same five-second observable-state budget as existing expect assertions.
}
module.exports = {settleMotion};
