const PATHS: Record<string, string> = {
  home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
  cart: "M3 4h2l2.4 11h10.2L20 7H6M9 20h.01M17 20h.01",
  bag: "M5 8h14l-1 12H6L5 8zM9 8a3 3 0 016 0",
  box: "M3 7l9-4 9 4v10l-9 4-9-4V7zM3 7l9 4 9-4M12 11v10",
  book: "M5 4h12a2 2 0 012 2v14H7a2 2 0 01-2-2V4zM5 18a2 2 0 012-2h12",
  gear: "M12 15a3 3 0 100-6 3 3 0 000 6zM19 12l2-1-2-4-2 .5-1.5-1L15 4h-4l-.5 2.5-1.5 1L7 7l-2 4 2 1v2l-2 1 2 4 2-.5 1.5 1L11 20h4l.5-2.5 1.5-1 2 .5 2-4-2-1v-2z",
  star: "M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9L12 3z",
  search: "M11 18a7 7 0 100-14 7 7 0 000 14zM21 21l-5-5",
  bell: "M6 17V11a6 6 0 1112 0v6l2 2H4l2-2zM10 21h4",
  menu: "M4 6h16M4 12h16M4 18h16",
  chevron: "M6 9l6 6 6-6",
  collapse: "M11 6l-6 6 6 6M19 6l-6 6 6 6",
  user: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21a8 8 0 0116 0",
  users: "M9 11a4 4 0 100-8 4 4 0 000 8zM2 21a7 7 0 0114 0M16 3.5a4 4 0 010 7M18 14.5a7 7 0 014 6.5",
  // Ikon manifest modul backend (`ModuleManifest.icon`).
  "check-circle": "M12 21a9 9 0 100-18 9 9 0 000 18zM8 12l3 3 5-6",
  paperclip: "M21 11l-8.5 8.5a5 5 0 01-7-7L14 4a3.5 3.5 0 015 5l-8.5 8.5a2 2 0 01-3-3L15 7",
  history: "M3 12a9 9 0 103-6.7L3 8M3 3v5h5M12 7v5l3 3",
  key: "M15 9a3 3 0 100-.01M10.5 13.5L3 21M6 18l2 2M8 16l2 2M15 3a6 6 0 11-4.2 10.2",
  coins: "M9 10c3.9 0 7-1.3 7-3s-3.1-3-7-3-7 1.3-7 3 3.1 3 7 3zM2 7v5c0 1.7 3.1 3 7 3s7-1.3 7-3M2 12v5c0 1.7 3.1 3 7 3 1.4 0 2.7-.2 3.8-.5M16 12c3.3.2 6 1.4 6 3v4c0 1.7-2.7 3-6 3",
  gauge: "M4 18a9 9 0 1116 0M12 14l4-4M12 14h.01",
  toggle: "M8 6h8a6 6 0 010 12H8A6 6 0 018 6zM16 15a3 3 0 100-6 3 3 0 000 6z",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3z",
  hash: "M5 9h14M5 15h14M10 3L8 21M16 3l-2 18",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  building: "M4 21V5a2 2 0 012-2h8a2 2 0 012 2v16M16 9h3a1 1 0 011 1v11M2 21h20M8 7h4M8 11h4M8 15h4",
  trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
};

export function hasIcon(name: string): boolean {
  return Object.hasOwn(PATHS, name);
}

export function Icon({ name, filled = false, className = "size-5" }: { name: string; filled?: boolean; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={`shrink-0 ${className}`}
    >
      <path d={PATHS[name] ?? PATHS.box} />
    </svg>
  );
}
