'use strict';
const SIZES = Object.freeze({ central: [1280, 800], panel: [420, 560], compact: [112, 112] });
function clamp(value, min, max) { return Math.min(Math.max(value, min), Math.max(min, max)); }
function dimensions(layout, menuOpen, area, bubble = false) {
  // Menu aberto tem prioridade sobre o balão; os dois são estados do Compacto.
  const size = layout === 'compact' && menuOpen ? [240, 360]
    : layout === 'compact' && bubble ? [240, 220] : SIZES[layout];
  if (!size) throw new Error('Invalid presentation');
  return { width: Math.min(size[0], area.width), height: Math.min(size[1], area.height) };
}
function clampBounds(bounds, area) {
  const width = Math.min(bounds.width, area.width), height = Math.min(bounds.height, area.height);
  return { x: Math.round(clamp(bounds.x, area.x, area.x + area.width - width)),
    y: Math.round(clamp(bounds.y, area.y, area.y + area.height - height)),
    width: Math.round(width), height: Math.round(height) };
}
function floatingBounds(layout, menuOpen, area, anchor, bubble = false) {
  const size = dimensions(layout, menuOpen, area, bubble);
  const right = anchor ? anchor.right : area.x + area.width - 24;
  const bottom = anchor ? anchor.bottom : area.y + area.height - 24;
  return clampBounds({ x: right - size.width, y: bottom - size.height, ...size }, area);
}
function centerBounds(area, remembered) {
  if (remembered) return clampBounds(remembered, area);
  const size = dimensions('central', false, area);
  return clampBounds({ x: area.x + (area.width - size.width) / 2,
    y: area.y + (area.height - size.height) / 2, ...size }, area);
}
function validatePresentation(value) {
  return value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).every(key => key === 'layout' || key === 'menuOpen' || key === 'onTop' || key === 'bubble')
    && Object.hasOwn(SIZES, value.layout) && typeof value.menuOpen === 'boolean'
    && (!Object.hasOwn(value, 'onTop') || typeof value.onTop === 'boolean')
    && (!Object.hasOwn(value, 'bubble') || typeof value.bubble === 'boolean');
}
// Horizontal one-pixel strips make a native circular/rounded hit-test region:
// transparent corners never intercept clicks on the windows underneath.
function shapeFor(width, height, circle, radius = 16) {
  const r = circle ? Math.min(width, height) / 2 : Math.min(radius, width / 2, height / 2);
  const strips = [];
  for (let y = 0; y < height; y++) {
    let inset = 0;
    if (y < r || y >= height - r) {
      const cy = y < r ? r : height - r;
      const dy = Math.abs(y + 0.5 - cy);
      inset = Math.max(0, Math.ceil(r - Math.sqrt(Math.max(0, r * r - dy * dy)) - 0.5));
    }
    if (width - inset * 2 > 0) strips.push({ x: inset, y, width: width - inset * 2, height: 1 });
  }
  return strips;
}
function compactMenuShape(width, height) {
  const diameter = Math.min(112, width, height);
  const menuHeight = Math.max(0, height - diameter - 16);
  const menu = shapeFor(width, menuHeight, false);
  const orb = shapeFor(diameter, diameter, true).map(strip => ({ ...strip,
    x: strip.x + width - diameter, y: strip.y + height - diameter }));
  return [...menu, ...orb];
}
module.exports = { SIZES, dimensions, clampBounds, floatingBounds, centerBounds, validatePresentation, shapeFor, compactMenuShape };
