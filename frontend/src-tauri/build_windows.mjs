// Build the x64 Windows installer with all offline runtime resources.
import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { homedir } from 'node:os'
import { delimiter, join } from 'node:path'
import { fileURLToPath } from 'node:url'

/** Run one build step and stop immediately if its process fails. */
function run(executable, args, options = {}) {
  const result = spawnSync(executable, args, { ...options, stdio: 'inherit' })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status ?? 1)
}

/** Resolve the release version with the same source and fallback order as the backend. */
function resolveAppVersion(executable, argsPrefix, projectRoot, env) {
  const source = [
    'from pathlib import Path',
    'try:',
    '    from launcher.version import CURRENT_VERSION',
    '    version = str(CURRENT_VERSION or "").strip()',
    'except Exception:',
    '    version = ""',
    'if not version:',
    '    for path in (Path("data/version.txt"), Path("version.txt")):',
    '        try:',
    '            version = path.read_text(encoding="utf-8").strip() if path.exists() else ""',
    '        except OSError:',
    '            version = ""',
    '        if version:',
    '            break',
    'print(version)',
  ].join('\n')
  const result = spawnSync(executable, [...argsPrefix, '-X', 'utf8', '-c', source], {
    cwd: projectRoot,
    env,
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  })
  if (result.error) throw result.error
  if (result.status !== 0) throw new Error('读取项目版本号失败。')
  const version = result.stdout.trim()
  if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/.test(version)) {
    throw new Error(`项目版本号无效：${version || '(empty)'}`)
  }
  return version
}

/** Prepare the package before invoking the Tauri CLI from the frontend directory. */
function main() {
  if (process.platform !== 'win32' || process.arch !== 'x64') {
    throw new Error('请在 Windows x64 构建机上生成此离线安装包。')
  }
  const args = process.argv.slice(2)
  if (args.some((value) => /^(--target(?:=|$)|-t)/.test(value))) {
    throw new Error('离线安装包固定使用 x86_64-pc-windows-msvc 目标，请勿传入其他目标。')
  }
  const frontend = fileURLToPath(new URL('../', import.meta.url))
  const projectRoot = join(frontend, '..')
  const script = fileURLToPath(new URL('./prepare_resources.py', import.meta.url))
  const cli = join(frontend, 'node_modules', '@tauri-apps', 'cli', 'tauri.js')
  if (!existsSync(cli)) throw new Error('请先在 frontend 目录运行 npm ci。')

  const cargoBin = join(process.env.CARGO_HOME || join(homedir(), '.cargo'), 'bin')
  const pathKey = Object.keys(process.env).find((key) => key.toUpperCase() === 'PATH') || 'Path'
  const env = { ...process.env, [pathKey]: cargoBin + delimiter + (process.env[pathKey] || '') }
  const cargo = spawnSync('cargo.exe', ['--version'], { env, stdio: 'ignore' })
  if (cargo.status !== 0) throw new Error('构建机需要安装 Rust/Cargo 与 MSVC 构建工具。')
  const python = spawnSync('py.exe', ['-3.12', '--version'], { env, stdio: 'ignore' })
  const executable = python.status === 0 ? 'py.exe' : 'python.exe'
  const argsPrefix = python.status === 0 ? ['-3.12'] : []
  const version = resolveAppVersion(executable, argsPrefix, projectRoot, env)
  console.log(`Using application version ${version}`)
  run(executable, [...argsPrefix, '-X', 'utf8', script], { cwd: frontend, env })
  run(process.execPath, [
    cli,
    'build',
    '--target',
    'x86_64-pc-windows-msvc',
    ...args,
    '--config',
    JSON.stringify({ version }),
  ], { cwd: frontend, env })
}

try {
  main()
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error))
  process.exitCode = 1
}
