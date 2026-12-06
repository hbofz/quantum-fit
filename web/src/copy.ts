// Every fixed string the workspace shows. Client data and engine sentences come from the event stream instead.

import { count, duration, figure, whole } from "./format";
import { cloudBatch, weightsUse } from "./session/record";
import type { QuantumRecordData } from "./session/types";

const capitalise = (words: string) => words.charAt(0).toUpperCase() + words.slice(1);

/** "Verifier" for "verifier": an agent's name with its hyphens read as spaces. */
export const specialist = (agent: string) => capitalise(agent.replaceAll("-", " "));

export const RUNNING = "Running";
/** The closing line for a session that ended, by its reason. */
export function endedSentence(reason?: string) {
  switch (reason) {
    case "error_max_budget_usd":
      return "This session reached its spending limit.";
    case "api_error":
    case "rate_limit":
    case "server_error":
      return "The model service was busy, so this session stopped.";
    case "cancelled":
      return "This session was stopped before the agent finished.";
    case "file space used up":
      return "This session used all of its file space.";
    case "idle":
      return "This session closed after a long time without activity.";
    case "server restarted":
      return "This session closed when the workspace server restarted.";
    case "server stopped":
      return "This session closed when the workspace server stopped.";
    default:
      return "This session has ended.";
  }
}

const API_ERRORS: Record<string, string> = {
  rate_limit: "the model service is busy",
  server_error: "the model service had a problem",
  overloaded: "the model service had a problem",
  billing_error: "the account could not be charged",
};

/** The error item's line, from the service's error code; the service's own text is never shown. */
export const apiError = (error: string) =>
  `The model service did not answer this turn (${API_ERRORS[error] ?? error.replaceAll("_", " ")}).`;

/** What a person on their own Anthropic key reads when the service refuses a call, by its error code. */
const KEY_ERRORS: Record<string, string> = {
  billing_error:
    "Your Anthropic balance has run out, or your monthly spend limit is reached. Add credit or raise the limit in the Anthropic console, then continue in a new session.",
  authentication_failed:
    "Your Anthropic key no longer works. Make a new key in the Anthropic console, sign out, sign in with the new key, then continue in a new session.",
  // a reached spend cap arrives as a rate limit too
  rate_limit:
    "Anthropic asked Quantum Fit to slow down, or your account reached its monthly spend cap. New accounts start with lower limits that rise as you use them. Wait a minute and continue in a new session; if it happens again, check your limits in the Anthropic console.",
};
const keyError = (code: string) =>
  KEY_ERRORS[code] ?? "Anthropic stopped this turn. Check your balance and limits in the Anthropic console, then continue in a new session.";

/** The close reasons that are the model service refusing a call, as opposed to the session's own limits. */
const SERVICE_REASONS = new Set([...Object.keys(KEY_ERRORS), "api_error", "server_error", "overloaded", "invalid_request", "account_on_hold", "unknown"]);

export const groupTitle = (agent: string, description: string) =>
  description ? `${specialist(agent)}: ${description}` : specialist(agent);

export const themeSwitch = (theme: string) => (theme === "dark" ? "Switch to light theme" : "Switch to dark theme");
export const END_SESSION = "End session";
export const END_NOW = "End now";
export const KEEP_WORKING = "Keep working";
export const VIEWS = { conversation: "Conversation", work: "Work" } as const;
export const NEW_CONTENT = "new content";

export const FAILED = "Failed";
export const NEW_ACTIVITY = "New activity below";
export const STOPPED = "Stopped";
export const openTab = (tab: string) => `Open ${tab}`;
export const composerCopy = {
  placeholder: "Reply, or change a constraint",
  attach: "Attach files",
  send: "Send",
  remove: (name: string) => `Remove ${name}`,
  notSent: "Not sent",
  label: "Message",
  stop: "Stop",
  stopping: "Stopping",
  notStopped: "Not stopped",
};

/* Login */

export const loginCopy = {
  lede: "Enter the passcode you were given with the link.",
  label: "Passcode",
  open: "Open workspace",
  opening: "Checking the passcode",
  refused: "Not opened",
  /** The login: the site's name and question, then a form for the person's own key beside the passcode. */
  site: {
    eyebrow: "Quantum Fit",
    title: "What do you want to solve on a quantum computer?",
    key: {
      title: "Use your own Anthropic key",
      lede: "Runs bill to your Anthropic account. Your sessions are yours alone.",
      code: "Access code",
      label: "Anthropic API key",
      open: "Open with my key",
      opening: "Checking the key",
      other: "Use a different key",
      note: "Your key stays in this browser and is only used to talk to Claude. It is never saved on the server.",
      blocked:
        "This browser is blocking storage for this site, so it cannot remember your key. Allow site data for this site, or use another browser.",
    },
    passcode: { title: "I have a passcode", lede: "For the shared demo. Runs are paid by the site.", open: "Open the demo" },
  },
};

const baseName = (path: unknown) => (typeof path === "string" ? path.split("/").filter(Boolean).at(-1) ?? path : "");
/** Text cut at a word boundary to at most n characters, with an ellipsis when it runs on. */
const clipWords = (text: string, n: number) => {
  if (text.length <= n) return text;
  const cut = text.slice(0, n + 1);
  return `${(cut.includes(" ") ? cut.slice(0, cut.lastIndexOf(" ")) : text.slice(0, n)).replace(/[\s,;:.&|-]+$/, "")}\u2026`;
};

/**
 * A command without a description, in a few words: a script it ran or wrote, else its first line with the folder
 * changes dropped and workspace paths shortened to their file names.
 */
function commandLabel(command: unknown): string {
  if (typeof command !== "string" || !command.trim()) return "Ran a command";
  let line = command.trim().split("\n")[0].trim();
  while (/^(cd|mkdir)\s+[^;&|]*(&&|;)\s*/.test(line)) line = line.replace(/^(cd|mkdir)\s+[^;&|]*(&&|;)\s*/, "");
  const wrote = line.match(/^cat\s*>\s*(\S+)\s*<</);
  if (wrote) return `Wrote ${baseName(wrote[1])}`;
  if (/^python3?\s+(-\w+\s+)*(-c\b|-\s*<<|<<)/.test(line)) return "Ran a Python snippet";
  const script = line.match(/^(?:python3?|bash|sh)\s+(?:-\w+\s+)*(\S+\.(?:py|sh))\b/);
  if (script) return `Ran ${baseName(script[1])}`;
  return `Ran ${clipWords(line.replace(/\/workspace\/(?:\S*\/)?/g, ""), 48)}`;
}

/** A rough length of time: "45 s", "2 min". */
const roughly = (s: number) => (s < 60 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

const OUTPUT_TYPES: Record<string, string> = {
  chart: "Chart",
  map: "Map",
  table: "Table",
  document: "Document",
  file: "File",
  image: "Image",
  html: "Interactive page",
};

export const site = {
  BUILT_ON: "Built with Pasqal’s emulators",
  USER_LABEL: "You",
  /** "Chart: Cost by depot set, version 2" */
  outputLine: (type: string, title: string, version: number) => `${OUTPUT_TYPES[type] ?? capitalise(type)}: ${title}, version ${version}`,
  /** An output card's caption: "Chart", or "Chart, version 2" once it has been republished. */
  outputKind: (type: string, version: number) => `${OUTPUT_TYPES[type] ?? capitalise(type)}${version > 1 ? `, version ${version}` : ""}`,
  /** An output card's right side: the way in, or that its output is already open in the workspace. */
  card: { open: "Open", showing: "Showing" },
  /** A file the person attached, opened in the workspace. */
  inputFile: {
    open: (name: string) => `Open ${name}`,
    caption: "Your file.",
    making: "Making a preview of this file.",
    backToFiles: "Back to files",
    close: "Close",
  },
  /** "Published Risk and return by holding, version 2" */
  republished: (line: string, version: number) => `${line}, version ${version}`,
  REPLY: "Reply, or add a file",
  fileTooLarge: "Each file can be at most 25 MB.",
  tooManyFiles: "Attach at most 5 files to one message.",
  CONFIG_FAILED: "The workspace server could not be reached. Check the connection and try again.",
  /** One plain line for a tool call, or "" for one that is not shown as a step. */
  stepLabel(name: string, input: any): string {
    switch (name) {
      case "bash":
        return typeof input?.description === "string" && input.description.trim() ? input.description.trim() : commandLabel(input?.command);
      case "read":
        return `Read ${baseName(input?.file_path)}`;
      case "write":
        return `Wrote ${baseName(input?.file_path)}`;
      case "edit":
        return `Edited ${baseName(input?.file_path)}`;
      case "glob":
      case "grep":
        return "Searched the files";
      case "publish":
        return `Published ${input?.title ?? "an output"}`;
      case "record_fit":
        return "Recorded whether Pasqal’s machines fit";
      case "run_quantum":
        return "Started a quantum run";
      case "quantum_status":
        return "Checked the quantum run";
      case "todo_write":
        return "";
      default:
        return capitalise(name.replaceAll("_", " ").trim());
    }
  },
  /** The step's line while it runs; a command's own description is shown as written. */
  stepLabelLive(name: string, input: any): string {
    switch (name) {
      case "read":
        return `Reading ${baseName(input?.file_path)}`;
      case "write":
        return `Writing ${baseName(input?.file_path)}`;
      case "edit":
        return `Editing ${baseName(input?.file_path)}`;
      case "glob":
      case "grep":
        return "Searching the files";
      case "publish":
        return `Publishing ${input?.title ?? "an output"}`;
      case "record_fit":
        return "Recording whether Pasqal’s machines fit";
      default:
        return site.stepLabel(name, input);
    }
  },
  quantumStarting: "Starting a quantum run",
  quantumSent: (n: string) => `Sent quantum run ${n}`,
  quantumWaiting: (n: string, phrase?: string) => `Waiting for quantum run ${n}${phrase ? `, ${phrase}` : ""}`,
  quantumChecked: (n: string) => `Checked quantum run ${n}`,
  /** Where a queued or running job is, by backend. */
  stagePhrase: {
    cloud: { queued: "queued on Pasqal’s cloud", running: "running on Pasqal’s cloud" },
    local: { queued: "waiting for this server’s emulator", running: "running on this server" },
  },
  stageNames: ["Prepared", "Queued", "Running", "Results"],
  /** "12 atoms, 500 readings, usually 3 s to 2 min", the range held together by no-break spaces */
  jobLine: (atoms: number, shots: number, lo: number, hi: number) =>
    `${count(atoms, "atom", "atoms")}, ${count(shots, "reading", "readings")}, usually\u00a0${roughly(lo)}\u00a0to\u00a0${roughly(hi)}`,
  THINKING: "Thinking",
  PLAN: "Plan",
  STOPPED: "Stopped.",
  STOPPED_WITH_ERROR: "stopped with an error",
  /** A step that failed and then ran again the same way and worked. */
  retried: (n: number) => (n === 1 ? "retried once" : n === 2 ? "retried twice" : `retried ${n} times`),
  OPEN_STEP: "Open this step",
  VERIFIER_TAG: "Verifier",
  fitLabels: {
    fits: "Fits Pasqal’s machines",
    partly_fits: "Partly fits Pasqal’s machines",
    does_not_fit: "Does not fit; solved classically",
  },
  status: {
    connecting: "Connecting",
    running: "Working",
    ready: "Ready for your next message",
    reconnecting: "Reconnecting",
    ended: "Session ended",
    lost: "Connection lost",
    failed: "Stopped after an error",
    /** "Running quantum run 2, 8 s" while it runs, else where it is: "Quantum run 2, waiting in the queue" */
    quantum: (n: string, state: string, elapsed: string) =>
      state === site.jobStates.running ? `Running quantum run ${n}, ${elapsed}` : `Quantum run ${n}, ${state.toLowerCase()}`,
  },
  /** A problem the person must act on, stated in one sentence and what to do next. */
  notice: {
    label: "Warning",
    /** On the person's own key, the key error's first sentence leads and the rest says what to do. */
    turnError: (error: string, ownKey = false) => {
      if (ownKey) {
        const [lead, ...rest] = keyError(error).split(/(?<=\.) /);
        return { lead, rest: rest.join(" ") };
      }
      return {
        lead: "The model service did not answer this turn.",
        rest: `${capitalise(API_ERRORS[error] ?? error.replaceAll("_", " "))}. Send your message again to carry on.`,
      };
    },
    budget: { lead: "This session reached its spending limit.", rest: "Continue in a new session to carry on from what it found." },
    notContinued: "The new session was not started.",
  },
  RETRY: "Retry",
  WORKING: "The agent is working. You can send your next message when it finishes.",
  progress: (done: number, total: number) => `${done} of ${total} steps done`,
  jobTitle: (id: string) => `Quantum run ${id.replace(/^q/, "")}`,
  /** The engine that ran a job, by the emulator name the server reports. */
  emulatorLabels: {
    "emu-sv": "Pasqal emu-sv on this server",
    "emu-mps": "Pasqal emu-mps on this server, approximate",
    "QuTiP exact": "Exact emulation on this server",
    EMU_MPS: "Pasqal cloud emulator (EMU_MPS)",
  } as Record<string, string>,
  atoms: (n: number) => count(n, "atom", "atoms"),
  shots: (n: number) => count(n, "shot", "shots"),
  /** "Usually 2 s to 1 min" */
  expected: (lo: number, hi: number) => `Usually ${roughly(lo)} to ${roughly(hi)}`,
  jobStates: {
    queued: "Waiting in the queue",
    waiting: "Waiting for another session’s quantum run",
    running: "Running",
    slow: "Taking longer than usual",
    done: "Finished",
    replayed: "Replayed from an earlier run",
    failed: "Did not finish",
    notStarted: "Did not start",
    stopped: "Stopped with an error",
  },
  /** The workspace's one tab for every quantum run of the session. */
  quantum: {
    title: "Quantum",
    /** "Quantum, 3 runs" */
    tabLabel: (n: number) => `Quantum, ${count(n, "run", "runs")}`,
    listLabel: "Quantum runs",
    runs: "Runs in this session",
    runTitle: (n: string) => `Run ${n}`,
    open: (n: string) => `Open quantum run ${n} in the Quantum tab`,
  },

  /** The closing line for a session that ended; on the person's own key, a refusal from the model service is said as a key error. */
  endedSentence: (reason?: string, ownKey = false) =>
    ownKey && reason && SERVICE_REASONS.has(reason)
      ? keyError(reason)
      : reason === "made room"
      ? "This session closed to make room for a new one."
      : endedSentence(reason),
  SITE: "Quantum Fit",
  HOME_STATEMENT: "What do you want to solve on a quantum computer?",
  HOME_LEDE:
    "Describe your problem and attach your data. The agent will look into it, solve it, and run it on Pasqal’s quantum emulators where the problem fits.",
  ENDED_NOTE: "This session has ended. Its outputs stay here.",
  CONTINUE_IN_NEW: "Continue in a new session",

  home: {
    placeholder: "Describe your problem, and attach the data behind it",
    samples: "Or try a sample",
    use: "Use this",
    liveOff: "Live sessions are turned off on this server.",
    notAttached: "Not attached",
    filesFailed: "The sample files could not be loaded. Try again.",
  },

  sidebar: {
    label: "Sessions",
    newSession: "New session",
    more: "Show more",
    show: "Show the sessions",
    hide: "Hide the sessions",
    today: "Today",
    yesterday: "Yesterday",
    working: "Working",
    runningRun: (n: number) => `Running, quantum run ${n}`,
    verdicts: { fits: "Fits", partly_fits: "Partly fits", does_not_fit: "Does not fit" },
    yourKey: "Your Anthropic key",
    signOut: "Sign out",
  },

  workspace: {
    label: "Workspace",
    outputs: "Outputs",
    empty: "Charts, tables, maps and documents the agent publishes appear here, and each one also as a card in the conversation.",
    none: "None yet",
    /** The version menu's button: "Version 2 of 2" */
    versionOf: (version: number, of: number) => `Version ${version} of ${of}`,
    /** Before the agent's note on what a version changed: "New in version 2:" */
    newIn: (version: number) => `New in version ${version}:`,
    chooseVersion: "Choose a version",
    /** The version button's name keeps its words: "Version 2 of 2, choose a version" */
    versionButton: (version: number, of: number) => `Version ${version} of ${of}, choose a version`,
    versionItem: (version: number) => `Version ${version}`,
    fullScreen: "Full screen",
    open: "Open",
    moreOutputs: (n: number) => `All outputs (${n})`,
    back: "Back",
    newer: "new",
    button: "Workspace",
    /** The reopen button's name: "Open the workspace, 3 items, with new items" */
    reopen: (n: number, unseen: boolean) => `Open the workspace, ${count(n, "item", "items")}${unseen ? ", with new items" : ""}`,
    files: "Files",
    close: "Close the workspace",
  },

  files: {
    inputs: "Your files",
    made: "Made by the agent",
    noFiles: "No files yet.",
  },

  inspector: {
    title: "Steps",
    elapsed: "Elapsed",
    back: (title?: string) => (title ? `Back to ${title}` : "Back"),
    steps: (n: number) => count(n, "step", "steps"),
    command: "Command",
    script: "Script",
    input: "Input",
    output: "Output",
    noOutput: "This step returned nothing.",
    stoppedWithError: "This step stopped with an error.",
    waiting: "This step is still running.",
    showAll: (n: number) => `Show all ${whole(n)} lines`,
    read: "Read",
    wrote: "Wrote",
    none: "Choose a step to see what it ran and what came back.",
    statements: "What the run did",
    embedding: (e: string) => `Embedding: ${e.replaceAll("-", " ")}`,
    mismatches: (n: number) =>
      n === 0 ? "The atom layout matches the problem graph exactly." : `${count(n, "pair", "pairs")} of atoms differ from the problem graph.`,
    fresnel: "Why it would not run on FRESNEL as is",
    best: (nodes: string[]) => `Best set found: ${nodes.join(", ")}`,
  },

  /** A finished quantum run as a record: labels and numbers only. */
  record: {
    sections: { atoms: "Atom assignment", conflicts: "Conflicts", register: "Register", pulse: "Pulse", readings: "Bitstrings" },
    weightsWords: { local: "weights through local detuning", after: "weights applied afterwards", none: "no weights" },
    /** "Pasqal emu-mps on this server, approximate, bond dimension 32, 30 atoms, 500 readings, queued 0 s, ran 2 min 08 s, weights through local detuning" */
    facts(d: QuantumRecordData) {
      const batch = cloudBatch(d);
      const bond = d.settings?.max_bond_dim;
      return [
        site.emulatorLabels[d.emulator] ?? d.emulator,
        bond != null ? site.record.bondDimension(bond) : "",
        count(d.atoms, "atom", "atoms"),
        count(d.shots, "reading", "readings"),
        d.timings.queued_s != null ? `queued ${duration(d.timings.queued_s)}` : "",
        d.timings.ran_s != null ? `ran ${duration(d.timings.ran_s)}` : "",
        site.record.weightsWords[weightsUse(d.facts)],
        d.replayed ? "replayed from an earlier run" : "",
        batch ? site.record.batch(batch) : "",
      ]
        .filter(Boolean)
        .join(", ");
    },
    batch: (id: string) => `Pasqal batch ${id.slice(0, 8)}`,
    bondDimension: (n: number) => `bond dimension ${whole(n)}`,
    atom: (k: number) => `atom ${k + 1}`,
    itemsAsAtoms: (n: number) => `${count(n, "item", "items")} as ${count(n, "atom", "atoms")}`,
    weightFact: (label: string | null) => (label ? `weight: ${label}` : "with weights"),
    weightHeader: (label: string | null) => (label ? capitalise(label) : "Weight"),
    pairs: (n: number) => count(n, "conflicting pair", "conflicting pairs"),
    /** "closer than 40 km", or in the problem's own units */
    closer: (radius: number, unit: "km" | null) => `closer than ${figure(radius)}\u00a0${unit ?? "units"}`,
    layout: (method: string) => `${method} layout`,
    /** "1 km is 0.16 µm" */
    scale: (umPerUnit: number, unit: "km" | null) => `1 ${unit ?? "problem unit"} is ${figure(umPerUnit)}\u00a0µm`,
    blockade: (um: number) => `blockade ${figure(um)}\u00a0µm`,
    mismatchedPairs: (n: number) => count(n, "mismatched pair", "mismatched pairs"),
    /** "Derby and Nottingham, 21.3 km apart, conflict; atoms 6.82 µm apart, outside the blockade" */
    mismatch: (
      p: { conflict: boolean; blockaded: boolean; distance: number | null; distance_um: number },
      a: string,
      b: string,
      unit: "km" | null,
    ) =>
      `${a} and ${b}, ${p.distance != null ? `${figure(p.distance)}\u00a0${unit ?? "units"} apart, ` : ""}${p.conflict ? "conflict" : "no conflict"}; ` +
      `atoms ${figure(p.distance_um)}\u00a0µm apart, ${p.blockaded ? "inside" : "outside"} the blockade`,
    pulseLength: (us: number) => `${figure(us)}\u00a0µs global pulse`,
    peak: (v: number) => `peak amplitude ${figure(v)}\u00a0rad/µs`,
    detuningRange: (lo: number, hi: number) => `detuning from ${figure(lo)} to ${figure(hi)}\u00a0rad/µs`,
    localDepth: (v: number) => `local detuning up to ${figure(v)}\u00a0rad/µs`,
    conflictsOf: (label: string) => `${label}’s conflicts`,
    otherConflicts: "Other conflicts",
    around: (radius: number, unit: "km" | null, label: string) => `${figure(radius)}\u00a0${unit ?? "units"} around ${label}`,
    blockadeAround: (label: string) => `Blockade around ${label}`,
    blocking: "Atoms that block each other",
    conflictOutside: "A conflict outside the blockade",
    blockadeNoConflict: "A blockade with no conflict",
    everyAtom: "Every atom",
    localOf: (label: string) => `${label} with its local detuning`,
    amplitudeAxis: "Amplitude, rad/µs",
    detuningAxis: "Detuning, rad/µs",
    micros: (n: number) => `${figure(n)}\u00a0µs`,
    microns: (n: number) => `${figure(n)}\u00a0µm`,
    /**
     * "500 readings, 86 distinct bitstrings, 12 most frequent shown" when the rows hold every reading; when only the
     * most frequent were kept, "256 most frequent of 500 readings kept, 12 most frequent shown".
     */
    readingsFacts: (r: { rows: { count: number }[]; shots: number }, shown: number) => {
      const held = r.rows.reduce((n, row) => n + row.count, 0);
      return [
        ...(held >= r.shots
          ? [count(r.shots, "reading", "readings"), count(r.rows.length, "distinct bitstring", "distinct bitstrings")]
          : [`${whole(r.rows.length)} most frequent of ${count(r.shots, "reading", "readings")} kept`]),
        r.rows.length > shown ? `${shown} most frequent shown` : "",
      ]
        .filter(Boolean)
        .join(", ");
    },
    reading: "Reading",
    seenHeader: "Times seen",
    check: "Rule check",
    scoreHeader: (label: string | null, weighted: boolean) => (label ? capitalise(label) : weighted ? "Score" : "Items kept"),
    /** "64, 12.8%": the count and its share of every reading */
    seen: (n: number, shots: number) => `${whole(n)}, ${((n / shots) * 100).toFixed(1)}%`,
    kept: "Kept the rule",
    repaired: (labels: string[]) => `Repaired, closed ${labels.join(", ")}`,
    best: "Best",
    /**
     * "Best set, 256 readings after repair, 10 as measured", the last part held together; without every reading, only
     * the count after repair.
     */
    bestSeen: (after: number, measured: number | null) =>
      `Best set, ${count(after, "reading", "readings")} after repair${measured == null ? "" : `, ${measured ? whole(measured) : "none"}\u00a0as\u00a0measured`}`,
    feasible: (n: number, shots: number) => `${whole(n)} of ${whole(shots)}`,
    feasibleLabel: "Readings that kept the rule as measured",
    randomBest: (n: number) => `Best of ${whole(n)} random choices`,
  },
};

/* Published outputs */

export const outputCopy = {
  unreadable: "This output could not be read. Publishing it again may fix it.",
  notShown: "Not shown",
  firstRows: (n: number, total: number) => `Showing the first ${whole(n)} of ${whole(total)} rows.`,
  showAll: (n: number) => `Show all ${whole(n)} rows`,
  download: "Download",
  page: (n: number, total: number) => `Page ${n} of ${total}`,
  morePages: (shown: number, total: number) => `The first ${whole(shown)} of ${whole(total)} pages are shown. Download the file for the rest.`,
  firstText: "Only the start of this file is shown. Download it for the rest.",
  noPreview: "No preview could be made of this file. Download it to open it.",
  sheets: "Sheets",
  moreSheets: (shown: number, total: number) => `Showing ${shown} of ${total} sheets. Download the workbook to see the rest.`,
  mapLabel: (title: string) => `Map: ${title}`,
  noTiles: "Basemap unavailable; the data is drawn on a plain background.",
  noWebgl: "This display cannot run the interactive map. Download the data to open it in a GIS tool.",
  otherValues: "Other values",
  chosenKey: (n: number) => `Chosen, ${whole(n)}`,
  otherKey: (n: number) => `Not chosen, ${whole(n)}`,
  ruleKey: "The rule the answer keeps",
  ruledOut: (by: string, distance?: string) => (distance ? `Not chosen: ${distance} from ${by}` : `Not chosen, ruled out by ${by}`),
  moreColumns: "Show the next columns",
  earlierColumns: "Show the earlier columns",
};
