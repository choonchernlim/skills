<!--
Purpose: Entry point for the skills collection: what each skill does, how to install one, and how to run the checks.
Type: readme-project
-->

# Skills

Agent skills for Claude Code, Codex, and other coding agents, installed with one `npx` command.

## Table of Contents

- [Introduction](#introduction)
- [Getting Started](#getting-started)
- [Live Checkout](#live-checkout)
- [Resources](#resources)

## Introduction

A skill is a folder of instructions that a coding agent loads when a task
calls for it. This repository holds the skills its author uses every day.
Each skill is self-contained, so you can install one without the others.

| Skill | What It Does |
| --- | --- |
| [grill-me](skills/grill-me/SKILL.md) | Interviews you until every decision is resolved, then records a versioned spec and plan, in a worktree when large. |
| [research](skills/research/SKILL.md) | Checks how proven sources solve a design question, then scores each decision against them. |
| [tokenminator](skills/tokenminator/SKILL.md) | Audits a repository for wasted agent tokens, fixes the mechanical part by script, and ships the check runner. |
| [docsmith](skills/docsmith/SKILL.md) | Writes READMEs, guides, requirements, and ADRs to one house style, checked by a linter. |
| [merge-worktree](skills/merge-worktree/SKILL.md) | Merges a finished worktree into its feature branch as one reviewed merge, then removes it. |
| [review-feature](skills/review-feature/SKILL.md) | Reviews everything merged into a feature branch since its last review as one change, then pushes the fixes you approve. |
| [release-feature](skills/release-feature/SKILL.md) | Takes an Azure DevOps feature branch through its environment branches, fixing failing CI until each pull request merges. |

## Getting Started

### Prerequisites

- [Node.js](https://nodejs.org/), which provides `npx`. Nothing is built or published.
- [Python 3](https://www.python.org/), for the scripts some skills run. Each uses the standard library only.

### Install With `npx skills`

The [skills CLI](https://github.com/vercel-labs/skills) clones this
repository and finds every `skills/<name>/SKILL.md`. It needs no account
and no configuration.

1. List the skills on offer.

   ```bash
   npx skills add choonchernlim/skills --list
   ```

2. Install one skill into the current project. The CLI asks which agents get it.

   ```bash
   npx skills add choonchernlim/skills --skill tokenminator
   ```

3. Or install every skill for every agent.

   ```bash
   npx skills add choonchernlim/skills --all
   ```

4. Add `-g` to install for your user account instead of one project. Add
   `-a` and `-y` to name the agent and skip the prompts.

   ```bash
   npx skills add choonchernlim/skills --skill tokenminator -g -a claude-code -y
   ```

The CLI installs copies, so a new commit here does not reach you on its
own. Fetch newer versions with the update command.

```bash
npx skills update
```

### Install by Hand

Clone the repository, then link one skill folder into the directory your
agent reads. Claude Code reads `~/.claude/skills`. Codex, Copilot, and
OpenCode read `~/.agents/skills`.

```bash
git clone https://github.com/choonchernlim/skills.git
ln -s "$PWD/skills/skills/tokenminator" ~/.claude/skills/tokenminator
```

A link stays current with `git pull`. Copy the folder instead when your
agent does not follow links.

### Usage

Describe the task and the agent picks the matching skill from its
description. You can also name the skill, for example `/tokenminator` in
Claude Code.

#### Run the Checks

One command runs every check: the script self-tests, the docs lint, the
`research.md` shape check, and the `AGENTS.md` path test. Run it before you commit a change.

```bash
scripts/check --full
```

It prints one line per check. Logs and a JSON summary land in `.check/`.

## Live Checkout

The author's machines skip the CLI and serve this checkout directly.

- The author's [dotfiles](https://github.com/choonchernlim/dotfiles) clone
  this repository beside themselves.
- `~/.agents/skills` links to the `skills/` folder of that clone, so an
  edit to a skill is live at once.
- Each `rebuild` of the dotfiles pulls the latest commit.
- Agents write runtime state such as `skills/.trash/` into the checkout.
  The `.gitignore` file keeps that state out of commits.

## Resources

| Resource | What It Answers |
| --- | --- |
| [skills CLI](https://github.com/vercel-labs/skills) | Every install flag, the agents it supports, and where it puts the copies |
| [LICENSE](LICENSE) | The MIT terms this repository is shared under |
