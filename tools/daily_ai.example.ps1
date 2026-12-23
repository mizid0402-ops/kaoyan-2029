<#
.SYNOPSIS
  EXAMPLE wrapper for settings.daily_ai_command (M47, WP4). Copy it to data\personal\ and
  edit; register the copy in kaoyan.workspace.local.yaml. Keep this file ASCII only.

.DESCRIPTION
  The runner calls the registered script as
    daily_ai.ps1 --pack-dir <staging\daily_routine\D> --prompt <prompts\daily_routine.md>
                 [--error-file <path>]
  with stdin closed, no console window and a 30 minute limit (the runner kills the whole
  process tree on timeout). The wrapper must run YOUR AI tool non-interactively and exit
  non-zero if the tool fails.

  This example is tool-agnostic on purpose: it does not assume any particular CLI. It only
  parses the three arguments and builds the task text. Fill in the harness call below.
  Until you do, it exits with code 2 and a message, so it can never silently do nothing.

  What the AI tool needs (contracts/daily_run.md, "AI hand-over"):
    read : the pack directory (pack.md, ai_context.md, m36_input.json: the stage items,
           knowledge points and materials needed for stage_item_index / citations),
           textbook PDFs, and the prompt files prompts\daily_routine.md and
           prompts\daily_learning_content.md (teaching requirements only)
    write: bundle.yaml, body-*.md, cards.tsv and stop.json INSIDE the pack directory only
  Recommended: give the tool a write permission limited to the pack directory and no shell
  or git access. The runner checks pack.json afterwards and treats a changed pack.json, or a
  receipt / formal lesson that appeared while the AI ran, as AI overreach.
#>

$packDir = $null
$promptFile = $null
$errorFile = $null
for ($i = 0; $i -lt $args.Count; $i++) {
    switch ($args[$i]) {
        '--pack-dir'   { $packDir = $args[++$i] }
        '--prompt'     { $promptFile = $args[++$i] }
        '--error-file' { $errorFile = $args[++$i] }
        default        { Write-Error "unknown argument: $($args[$i])"; exit 2 }
    }
}
if (-not $packDir -or -not $promptFile) {
    Write-Error 'usage: daily_ai.ps1 --pack-dir <dir> --prompt <file> [--error-file <file>]'
    exit 2
}

$task = "Follow the instructions in the prompt file '$promptFile' for the pack directory '$packDir'."
if ($errorFile) {
    $task += " The previous bundle was rejected; the error is in '$errorFile'. Fix bundle.yaml and the body files; do not edit pack.json."
}

# ---- Fill in your harness call here -------------------------------------------------
# Example shape only (replace with the real command of your DeepSeek harness):
#   & 'C:\path\to\your-harness.exe' --non-interactive --workdir $packDir --prompt-file $promptFile --message $task
#   exit $LASTEXITCODE
Write-Error 'daily_ai.example.ps1 is an example: edit this file and call your AI harness.'
exit 2
