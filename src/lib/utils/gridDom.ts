/** DOM actions backing the entity grid's spreadsheet behaviours. */

/** Publish the grid's horizontal scroll offset for sticky cells to subtract. */
export function scrollTracker(node: HTMLElement) {
  let frame = 0;

  function apply() {
    frame = 0;
    node.style.setProperty('--grid-scroll-x', `${node.scrollLeft}px`);
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(apply);
  }

  apply();
  node.addEventListener('scroll', schedule, { passive: true });
  return {
    destroy() {
      node.removeEventListener('scroll', schedule);
      if (frame) cancelAnimationFrame(frame);
    }
  };
}

/**
 * Grow an inline editor past its cell so long values stay readable while editing.
 * Takes the draft as a parameter so the editor is resized once the value it opens
 * with has landed, not just on later keystrokes.
 */
export function autoWidth(node: HTMLElement, _value?: unknown) {
  let frame = 0;

  function apply() {
    frame = 0;
    const cell = node.closest('td');
    const min = cell ? cell.clientWidth : 0;
    if (node instanceof HTMLInputElement) {
      node.style.width = '0';
      node.style.width = `${Math.max(min, node.scrollWidth + 18)}px`;
    } else {
      node.style.minWidth = `${min}px`;
    }
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(apply);
  }

  apply();
  schedule();
  node.addEventListener('input', apply);
  return {
    update() {
      schedule();
    },
    destroy() {
      node.removeEventListener('input', apply);
      if (frame) cancelAnimationFrame(frame);
    }
  };
}
