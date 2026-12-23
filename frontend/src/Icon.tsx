// Line icons share a 24-unit grid and inherit their control's text color.
const paths = {
  Overview: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  Markets: "M3 3v18h18M9 3v4m-2 0h4v6H7zM9 13v4m8-13v6m-2 0h4v5h-4zm2 5v3",
  Fundamentals: "M2 8l10-5 10 5H2zm3 3v7m5-7v7m4-7v7m5-7v7M2 21h20",
  Indicators: "M4 4v16m4-16v16m4-16 3 16m1-16 5 16",
  "Expression Designer":
    "M3 3h7v7H3zM14 14h7v7h-7zM6.5 10v4a3.5 3.5 0 0 0 3.5 3.5h4",
  Experiments: "M8 3h8M10 3v6l-6 10q-1 2 2 2h12q3 0 2-2L14 9V3M7 14h10",
  Results: "M3 3v18h18M8 15v-4m5 4V5m5 10V8",
  Displays: "M3 4h18v13H3zM12 17v4m-4 0h8",
  Settings:
    "M10 2h4l.7 2.8 2 .9 2.5-1.2 2.1 3.6-2.1 2v3.8l2.1 2-2.1 3.6-2.5-1.2-2 .9L14 22h-4l-.7-2.8-2-.9-2.5 1.2-2.1-3.6 2.1-2v-3.8l-2.1-2 2.1-3.6 2.5 1.2 2-.9L10 2zM8.5 12a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0",
  Notifications: "M6 9a6 6 0 0 1 12 0q0 6 3 8H3q3-2 3-8m4 11q2 3 4 0",
  Minimize: "M5 12h14",
  Maximize: "M5 5h14v14H5z",
  Close: "M5 5l14 14M5 19 19 5",
  Focus: "M9 3H3v6m12-6h6v6M3 15v6h6m6 0h6v-6",
  Pulse: "M2 12h5l3-8 4 16 3-8h5",
  Database:
    "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0m0 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  Processor:
    "M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
  Replay: "M3 4v6h6M3 10a9 9 0 1 1 1 7m8-10v5l4 2",
  Inspector: "M3 6h4m4 0h10M3 18h10m4 0h4M7 4h4v4H7zM13 16h4v4h-4z",
  Tools:
    "M14 6a5 5 0 0 0-5 6L3 18a2 2 0 1 0 3 3l6-6a6 6 0 0 0 8-7l-4 4-4-4 4-4Z",
  Arrow: "M4 12h15m-6-6 6 6-6 6",
  Clock: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0m9-5v5l4 2",
};
export type SymbolName = keyof typeof paths;
export function Icon({ name }: { name: SymbolName }) {
  return (
    <svg
      aria-hidden="true"
      className="symbol"
      viewBox="0 0 24 24"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      fill="none"
    >
      <path d={paths[name]} />
    </svg>
  );
}
