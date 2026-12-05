import axe from "axe-core";

/** Jalankan axe-core di jsdom; kembalikan pelanggaran critical/serious saja. */
export async function seriousViolations(container: Element) {
  const res = await axe.run(container, {
    rules: { "color-contrast": { enabled: false } }, // jsdom tak punya layout/CSS; kontras dijaga di token
  });
  return res.violations
    .filter((v) => v.impact === "critical" || v.impact === "serious")
    .map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}
