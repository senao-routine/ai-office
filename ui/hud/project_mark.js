// Use the very same five rows as the chest and flag. The adjacent project
// name supplies the accessible label. Only a changed assignment updates DOM.
import masks from "../core/project_masks.json" with { type: "json" };

export function projectMark(tile) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", "10");
  svg.setAttribute("height", "10");
  svg.setAttribute("viewBox", "0 0 5 5");
  svg.setAttribute("shape-rendering", "crispEdges");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("data-project-mark", tile);
  const path = document.createElementNS(ns, "path");
  const dots = [];
  masks[tile].forEach((row, y) => {
    for (let x = 0; x < row.length; x++) if (row[x] !== ".") dots.push(`M${x} ${y}h1v1h-1z`);
  });
  path.setAttribute("d", dots.join(""));
  path.setAttribute("fill", "currentColor");
  svg.append(path);
  return svg;
}

export function syncProjectMark(anchor, tile) {
  const old = anchor.nextElementSibling;
  if (old?.hasAttribute("data-project-mark")) {
    if (old.getAttribute("data-project-mark") !== tile) old.replaceWith(projectMark(tile));
  } else anchor.after(projectMark(tile));
}
