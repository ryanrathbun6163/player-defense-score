# Who challenged the shot?

On one Minnesota possession, the system identified Chris Andersen challenging J. J. Barea but left open the possibility that another defender also challenged. The provisional reference supported the Andersen call. The scorer credited the supported name and withheld full-answer credit because the system had left its answer incomplete. That distinction matters in a player evaluation: identifying one contribution and accounting for every defender are different claims.

## How the pilot worked

The study selected three official fourth-quarter field-goal attempts per game across four March 2013 Miami games. All 12 shots stayed in the sample. The system received the shooter, roster and event-derived lineup context, plus a fixed eight-second clip aligned by the game clock. It had to locate the ball leaving the shooter's hand and identify a visible challenge during that release interval.

The candidate used GPT-6.1 Sol at high reasoning effort. The comparison rule picked the nearest visible opposing player's head across the release frames, using the same visual observations as the candidate. It abstained when the nearest player changed, the geometry was ambiguous or the identity could not be resolved.

Two isolated AI reviewers using GPT-6.2 Astra independently read each shot. Selected shots received a third reading. The reference versions were sealed before the candidate ran. Shared model-family errors are possible, and these references have no independent human accuracy estimate.

| Four-game pilot | Candidate | Nearest visible head |
|---|---:|---:|
| Shots receiving an answer, out of 12 scheduled | 11/12 | 6/12 |
| Exact challenger set or clear-none agreement, out of 10 complete references | 9/10 | 5/10 |
| Named claims supported / contradicted / unverified by the primary reference | 9 / 0 / 1 | 5 / 1 / 0 |
| Known named challenges missed under the primary reference | 0 | 4 |
| False challenge calls on the one clear-none case | 0/1 | 1/1 |

The candidate's coverage and complete-answer agreement held across all three reference versions. One version-dependent name accounts for the candidate's unverified claim. The baseline missed four known challenges by abstaining and credited a defender on the one shot judged to have no visible challenge. Neither method substituted the wrong player for a known challenger. On the five assessable positive cases where both named a player, both named the same supported defender.

The pilot justified testing on more games. Four related games offer little evidence about other teams, and a single clear-none shot cannot establish a false-call rate. The 9/10 result measures agreement with complete provisional judgments. Overall automatic accuracy is unknown.

## Inspect the implementation

- The adapter selects native frames, keeps track of which frames support an identity and preserves uncertainty when it cannot establish release. [Frame and response adapter](../src/shot_contest/adapter.py)
- The subscription workflow uses that adapter to build each request. It binds replies to the originating workflow and keeps private file paths and earlier reviewers' answers out of the model input. [Request construction](../src/shot_contest/subscription_packets.py) · [Isolation tests](../tests/test_shot_contest_subscription_packets.py)
- The baseline computes image-plane distances with the source aspect ratio and returns the reason when it abstains. [Nearest-visible-head baseline](../src/shot_contest/baseline.py)
- The scorer counts wrong-player substitutions, unverified claims, missed names and false calls separately. Coverage uses every scheduled shot, including unavailable inputs. [Scorer](../src/shot_contest/scorer.py) · [Synthetic scoring cases](../tests/test_shot_contest_scorer.py)

From the repository root, run the scorer tests with Python 3.11 or later:

```bash
python -m unittest discover -s tests -p "test_shot_contest_scorer.py" -v
```

These examples use synthetic observations and run without footage, model weights, API keys or a GPU.

## Next evaluation

The follow-up sample contains 24 official fourth-quarter attempts across eight other games, ten teams and two seasons (2011–12 and 2017–18). The selection was frozen before viewing the footage. Twenty-three clips are ready. For the remaining attempt, the game clock could not be verified in the selected broadcast editions. That shot stays in the coverage denominator.

The infrastructure passed 49 focused offline checks and a full simulated run. An injected interruption after an answer was saved verified that the workflow could recover it and finish without submitting that shot again. The eight-game basketball evaluation awaits execution.
