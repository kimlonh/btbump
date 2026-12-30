# Text for the submission form

**Project name:** btbump

**Track:** Developer Tools & Infrastructure

**One line:** Shows which lines of your code a bittensor SDK upgrade breaks or quietly changes, before you merge it.

## Overview

The bittensor 11 SDK ships often, and patch releases change behaviour. `BurnedRegister(netuid=1)` is
valid on 11.0.2 and on 11.3.18, but it now sends a different chain call, with a price tolerance the
caller never set. Installing the new version does not show that.

btbump downloads both wheels from PyPI, reads them without installing or running them, and follows
your code through both releases. It reports each affected line: removed names, arguments that no
longer fit, changed defaults, and intents that send a different chain call. `btbump trace` names the
release where each change starts and the last one you can take without a break. It is a command line
tool and a GitHub Action.

## What is different

Most migration tools for Bittensor handle the one-time move from SDK v9/v10 to v11. btbump is for
every upgrade after that. It derives the changes from the two releases, so there is no rule list to
maintain.

## Evidence

- 2,355 SDK signatures compared with the real installed SDKs: 0 differences.
- 11.0.0 to 11.3.18: 119 of 119 broken calls found in 2,940 random calls, with 0 false alarms.
- Both checks are in `validation/` and in CI. The README lists the limits.

## Go to market

1. **Who:** maintainers of subnets, validators and tools that depend on `bittensor`. Several already get
   automatic Dependabot pull requests for it.
2. **How they find it:** publish to PyPI and the GitHub Marketplace, then offer the Action to active
   subnets whose upgrade pull requests are open.
3. **Free and open source (MIT).** A possible paid service later: watch many repositories and alert
   their owners when a new SDK release affects them.
4. **First measure of success:** ten subnet repositories running the Action.

## Disclosure

New project, built during the hackathon. Code, tests, documentation and the demo video were made with
an AI assistant (Claude).
