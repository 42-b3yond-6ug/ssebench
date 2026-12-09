/**
 * How the task languages of the task config are named in the UI.
 */

const LANGUAGE_NAMES: Record<string, string> = {
  c: "C",
  "c++": "C++",
  cpp: "C++",
  csharp: "C#",
  go: "Go",
  rust: "Rust",
  typescript: "TypeScript",
  javascript: "JavaScript",
  python: "Python",
  java: "Java",
}

/** `typescript` → "TypeScript"; a language without a name here as it is */
export function languageName(language: string): string {
  return LANGUAGE_NAMES[language.toLowerCase()] ?? language
}
