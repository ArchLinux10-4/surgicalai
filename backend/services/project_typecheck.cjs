"use strict";

const fs = require("node:fs");
const path = require("node:path");
const ts = require(process.argv[2]);
const { root, candidates } = JSON.parse(fs.readFileSync(0, "utf8"));
const files = new Map(Object.entries(candidates).map(([name, text]) => [path.join(root, name), text]));
const relative = name => path.relative(root, name).split(path.sep).join("/");
const message = d => ts.flattenDiagnosticMessageText(d.messageText, " ");
const fail = reason => { throw new Error(reason); };

// Config glob expansion and module resolution must see the same virtual tree,
// including directories that do not yet exist. Never add excluded files as roots.
function overlay() {
  const dirs = new Map();
  for (const file of files.keys()) {
    for (let child = file; child !== root; child = path.dirname(child)) {
      const parent = path.dirname(child);
      if (!dirs.has(parent)) dirs.set(parent, new Set());
      dirs.get(parent).add(path.basename(child));
    }
  }
  const sys = ts.sys;
  function entries(dir) {
    const names = new Set(dirs.get(path.resolve(dir)));
    if (sys.directoryExists(dir)) {
      for (const name of fs.readdirSync(dir)) names.add(name);
    }
    const result = { files: [], directories: [] };
    for (const name of names) {
      const target = path.join(dir, name);
      if (system.directoryExists(target)) result.directories.push(name);
      else if (system.fileExists(target)) result.files.push(name);
    }
    return result;
  }
  const system = {
    ...sys,
    getCurrentDirectory: () => root,
    fileExists: name => files.has(path.resolve(name)) || sys.fileExists(name),
    readFile: (name, encoding) => files.get(path.resolve(name)) ?? sys.readFile(name, encoding),
    directoryExists: dir => dirs.has(path.resolve(dir)) || sys.directoryExists(dir),
    getDirectories: dir => entries(dir).directories,
    readDirectory: (dir, extensions, excludes, includes, depth) =>
      ts.matchFiles(dir, extensions, excludes, includes, sys.useCaseSensitiveFileNames,
        root, depth, entries, sys.realpath),
  };
  return system;
}

function nearest(file) {
  for (let dir = path.dirname(file); ; dir = path.dirname(dir)) {
    const config = path.join(dir, "tsconfig.json");
    if (ts.sys.fileExists(config)) return config;
    if (dir === root) fail(`No tsconfig.json for ${relative(file)}`);
  }
}

function parse(config, system) {
  const parsed = ts.getParsedCommandLineOfConfigFile(config, {}, {
    ...system, onUnRecoverableConfigFileDiagnostic: d => fail(message(d)),
  });
  // A previously empty include glob may be populated by the first new file.
  for (const d of parsed.errors) if (d.code !== 18003) fail(message(d));
  if (parsed.options.noCheck) fail(`noCheck enabled in ${relative(config)}`);
  return parsed;
}

function diagnostics(config, system, required) {
  const parsed = parse(config, system);
  const host = ts.createCompilerHostWorker(parsed.options, false, system);
  const program = ts.createProgram({
    rootNames: parsed.fileNames, options: parsed.options,
    projectReferences: parsed.projectReferences, host,
  });
  for (const file of required) {
    const source = program.getSourceFile(file);
    if (!source || source.text !== files.get(file) || source.checkJsDirective?.enabled === false ||
        (source.isDeclarationFile && parsed.options.skipLibCheck) ||
        program.isSourceFileFromExternalLibrary(source)) {
      fail(`Cannot verify ${relative(file)} in ${relative(config)}`);
    }
  }
  const errors = [];
  for (const d of ts.getPreEmitDiagnostics(program)) {
    if (d.category !== ts.DiagnosticCategory.Error) continue;
    if (!d.file || d.start == null || d.file.fileName.endsWith(".json")) {
      // Explicit "files" can name a candidate which doesn't exist on disk yet.
      if (!required.length && d.code === 6053) continue;
      fail(`TS${d.code} ${message(d)}`);
    }
    const name = relative(d.file.fileName);
    const { line, character } = d.file.getLineAndCharacterOfPosition(d.start);
    const text = d.file.text;
    const end = text.indexOf("\n", d.start);
    const context = text.slice(text.lastIndexOf("\n", d.start - 1) + 1, end < 0 ? undefined : end).trim();
    const span = text.slice(d.start, d.start + d.length);
    const detail = `TS${d.code} ${message(d)}`;
    errors.push({
      key: JSON.stringify([name, detail, context, span]),
      display: `${name}:${line + 1}:${character + 1} ${detail}`,
      unresolved: [2307, 2792, 7016].includes(d.code),
    });
  }
  return errors;
}

function check() {
  const after = overlay();
  const before = { ...ts.sys, getCurrentDirectory: () => root };
  const groups = new Map();
  for (const file of files.keys()) {
    const config = nearest(file);
    if (!groups.has(config)) groups.set(config, []);
    groups.get(config).push(file);
  }
  const result = [];
  for (const [config, required] of groups) {
    const included = new Set(parse(config, after).fileNames);
    for (const file of required) {
      if (!included.has(file)) fail(`${relative(file)} excluded from ${relative(config)}`);
    }
    const counts = new Map();
    for (const { key } of diagnostics(config, before, [])) {
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    for (const { key, display, unresolved } of diagnostics(config, after, required)) {
      if (counts.get(key)) {
        if (unresolved) fail(`Unresolved dependency: ${display}`);
        counts.set(key, counts.get(key) - 1);
      } else {
        result.push(display);
      }
    }
  }
  return result;
}

try {
  process.stdout.write(JSON.stringify({ diagnostics: check() }));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
