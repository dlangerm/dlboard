# Runs, pins and comparisons

Every page of a project has a list of runs in its sidebar: an experiment's runs, the runs of a comparison, or the project's pinned runs.
They work the same way on all three, so what you learn on one is what you do on the others.

## The run list

- **The eye** draws a run in the charts, or takes it out of them.
  On an experiment it is saved with the view (a view remembers which runs it draws); on a comparison it is yours alone, in the address bar, and saves nothing.
  The eye in the header does it for every run the list's filters let through, as the checkbox in the header selects them: open if they are all drawn (a click hides them all), faint if some are, and closed if none is (a click draws them all).
- **The checkbox** only selects a run.
  Once one is selected, the bar of actions on the selection takes the place of the row over the list, so the list never moves: it says how many are selected, with **✕** to deselect them all and give the row back.
  Its everyday actions are in sight, grouped by what you are doing:
  - **Compare** looks at them together: **Diff side by side** (the A/B comparison, for up to five, of their hyperparameters, their [context](client.md) -- commit, command, packages, machine -- and latest metrics), a **New comparison** of them, or **Add to** one ([below](#comparisons)).
  - **Pin** pins them in a colour, or takes back a pin of yours ([below](#pins)).
  - **Tags** puts a tag on them or takes one off ([below](#tags)).
  - **⋯** holds the rest: **Keep** or **Release** them ([retention](retention.md): a kept run, with a lock after its name, is never deleted by retention), **Remove from comparison** on a comparison, and **Delete** (asking first, and saying how many), last and in red.

  The checkbox in the header selects the runs the list's filters match, not every run of a long experiment.
- **A run's ⋯**, at the end of its row as you hover it, acts on that run alone, without selecting it: a tag to add (type it and press Enter) or one of its tags to remove, **Keep** or **Release**, **Remove from comparison** on a comparison, and **Delete**.
- **A run's name** is a link to the run: its experiment with only that run drawn, and a banner that says so and links back to the view's own runs.
  Like the tab you are on, it is yours alone and saves nothing.
- **The experiment's name**, in the breadcrumb, is a menu of the project's experiments to switch to.

## Pins

A pin flags a run, and says who flagged it.
It is project-wide: everyone who can see the run sees its pins.
A run can be pinned the moment it exists, whether or not it has logged anything yet, and by the script that launches it (`DLBoardLogger(..., pin=PinColor.RED)`, see [client.md](client.md#how-it-works)).

![A comparison of a learning-rate sweep and the baseline experiment, with each run's pins in the sidebar](images/comparison.png)

- **Colours.**
  A pin is plain or one of nine colours, so a team can keep its own set apart from another's: red for one team's candidates, green for the runs under review.
  A colour is always shown as a pin in that colour, never by its name.
  You can pin a run in as many colours as you like, once each.
- **A run's pins are one pin**, filled with all its colours (a wheel of them, if there are several).
  Hover it to see who pinned the run in each.
  Click it to pin the run in other colours, or take your own pin back: another person's pin is theirs to take back.
- **Pin a selection** with the bar's **Pin** menu: every selected run, in one colour.
  Under **Unpin** it offers the colours you hold on the selected runs, and the notice a pin shows has a **Compare every pin →** link that compares every run of the project pinned in that colour (the same as the **Pins** menu, below).
- **Find a pinned run** with the **Pins** menu over the list: its chips (one for each colour something in the list is pinned in) show only the runs pinned in the colours you pick, however far down the list they are, and the menu's button is marked while one is picked.
  Under them it compares every run of the project pinned in a colour ([below](#comparisons)); neither needs anything selected.
- **The project page** lists the project's pinned runs in its sidebar: a row for each run, however many pins it has, paged, and filtered by colour, who pinned it, experiment and name.
  The filters and the page are in the address bar, so "Alice's red pins in this experiment" is a link you can send.

## Tags

A tag is a label the project shares: `baseline`, `ablation/lr`, `sweep-3`.
Where a pin says who flagged a run, a tag says what the run is, so it has no owner and no colour.
Everyone who can see the run sees its tags, and an editor of the project puts them on and takes them off.

- **Tagging.**
  Select runs, open the bar's **Tags**, type a tag (it offers the project's tags as you type) and click **Add**, or **Remove** to take it off them.
  One run is tagged from its own **⋯** too.
  A script tags its run as it launches it (`dlboard.init(..., tags=["baseline"])`, see [client.md](client.md#how-it-works)).
  A tag is stored in lower case, with its spaces trimmed and runs of them made one, so `"Baseline "` and `baseline` are the same tag.
  It is at most 64 characters long.
- **Finding runs by tag.**
  A run's tags follow its name in every run list, and the **Run** column's filter matches them as well as the name: `baseline` keeps the runs tagged that.
  A chart's run picker finds a run by its tag too, and a link to one run shows its tags in the banner above the charts.

![The run list with each run's tags after its name, one more run selected and being tagged from the bar's Tags menu](images/run-tags.png)

## Comparisons

A comparison is a page of charts, like an experiment's, over a list of runs you chose from any experiments of a project.
It belongs to whoever made it, and can be shared with the project.
A project's comparisons are cards on its page, a page of them at a time with a filter by name, as its experiments are.

- **Start one from the project page.**
  Its **Comparisons** tab takes a name and opens a comparison with no runs or charts in it yet, and **Add runs** up to put some in.
- **Start one from runs.**
  On the run list of an experiment or a project, **Compare** has **New comparison** (from the selected runs) and **Add to** (the comparisons you may add to, the first few).
  A new one starts with the panels and columns of the page it is made on, never its run selection.
  Either takes you to the comparison.
- **On a comparison you may change, runs are added to it, not to a new one.**
  There **Compare** reads **Add to this comparison**, and the **Pins** menu adds what is pinned in a colour to it.
  The comparison stays where it is, with its panels and its URL, and its run list is drawn again with the runs added.
  A view is not forked by a change to the runs it shows.
- **Compare what is pinned.**
  The **Pins** menu over a list lists each colour something is pinned in, with how many runs it holds, and compares every one of them, whoever pinned it.
  Pin a run in each of two experiments and compare them in two menus.
  Comparing the same runs again from an experiment or project opens the comparison you already made of them, rather than another copy.
- **Add runs** on the comparison itself, if you may: every run of the project pinned in the colours you pick (it says how many that adds first), or runs searched in one experiment.
  Its window closes once runs are added, and stays open when none were (they are in it already, or are more than it can hold), so you can pick again.
  Runs are labelled "experiment / run" in every chart's tooltip, since two experiments can each have a run called `fluffy-otter`.
- **Take runs out** (select them, then **⋯** › **Remove from comparison**, or one from its own **⋯**) or add them, if you may: the runs of a *shared* comparison are any editor's to add and take out, so a team can keep one list up to date, and a private comparison's are its owner's.
  Anyone else is not offered them.
- **Who can change what else.**
  A comparison's charts and settings stay its owner's: editing them as anyone else saves a copy of your own (which keeps what you had hidden), as editing someone else's saved view does.

A comparison holds at most `DLBOARD_MAX_COMPARISON_RUNS` runs (100 by default), however it was filled: starting or adding to one that would hold more is refused, with how many fit.
A run that was deleted still counts until it is purged.
Its list starts with the columns of the experiment it was started from (hyperparameters, and the latest value of each metric), since across experiments the config is often what tells two runs of the same name apart.
Its **Columns** picker, the same as an experiment's, chooses others from the hyperparameters of its runs and the metrics of their experiments, and **Apply** saves them in the comparison (in a copy of your own, if it is not yours).

### What a comparison costs

A comparison reads each experiment it draws from separately, on the same indexes as an experiment page, so what it reads is that of the runs it holds and not of how much else the project has logged.
It does read each experiment on its own, though: a comparison of runs from 30 experiments makes about 30 times the reads of one experiment's page for the same charts (measured on Postgres with 100 runs and six line charts: 13 queries and a third of a second in one experiment, 391 queries and under three seconds across 30).
Keep a comparison to the few experiments you are really comparing.
The columns a key picker offers are kept per experiment until it changes, so searching them costs a lookup of each experiment rather than a listing of its keys.

The metrics that suggested charts and auto-populate offer are those the *experiments* of a comparison's runs logged, not only the comparison's own runs, so a comparison of one run of a big sweep is offered charts of keys that run never logged, and they draw empty.

A comparison page works as an experiment's does with what is logged: its charts follow it live (the poll watches every experiment the comparison draws runs of), and **Diff side by side** compares its runs whatever experiments they are of, named "experiment / run" as in its charts.
