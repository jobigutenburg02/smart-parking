# Validation report

Every concern from the first project audit was tested again, together with problems found during this review. Tests ran on an AMD Ryzen 5 5600H laptop with an RTX 3050 Laptop GPU under WSL2, with separate throwaway databases. "Old" is the original version of the project.

## Results

| Original concern | Implemented solution | Test performed | Actual result | Remaining limitation |
|---|---|---|---|---|
| **Performance** | | | | |
| Long wait before results | Overlay drawn in the browser, detector on CUDA, OCR on one thread | Six-car clip, 3 runs each, fresh processes | Wait 49.2 s before, 8.5 s now (CUDA), 14.7 s (CPU), 0.1 s in live mode | Clip made from still photos |
| Model inference speed unknown | Per-frame timing with the raw hardware clock | Same runs, 188 analyzed frames | Average 22.3 analyzed frames per second, median 32 ms, P95 121 ms on CUDA. 12.9, 67 ms and 144 ms on CPU | Varies with other programs and laptop power settings |
| Speed at other resolutions | Decoding separate from inference | 360p, 720p, 1080p60 and 4K, CPU and CUDA, 3 runs each | End-to-end processing of 20 to 23 analyzed frames per second up to 1080p on CUDA, 10 to 13 on CPU. Videos play at their own 30 or 60 fps, because only 6 frames per second are analyzed | 4K is limited by decoding, at about 10 on both. Analyzing every frame of a 30 or 60 fps video in real time is not possible on this laptop |
| GPU may be missing or fail | Automatic CPU fallback | No visible GPU; GPU memory error simulated after 40 calls | Both runs completed all 94 frames and read 3 of 3 cars | After a failure the CPU is used until the app restarts |
| Video re-encoded needlessly | Original file streamed to the browser | SHA-256 of the served file compared with the original | Identical | Formats the browser cannot play are converted once |
| Benchmarks used an inaccurate clock (new) | Published runs timed with the raw hardware counter. New runs use `time.monotonic_ns()` and record its error | 43 s compared with Windows during the fault, 75 s after it | During the fault the monotonic clock ran at 92.9% speed, afterwards at 100.0%. The raw counter was exact both times | If the fault returns, live speeds are off by its size. The app and the benchmark then say so |
| **Plate recognition** | | | | |
| 67% of single-line plates right | Crop leveled, text row cut out | Same 39 labelled test plates | **87%** (34 of 39) | 3 not detected, 2 misread |
| 0 of 19 two-line plates right | Rows separated and read one by one | Same 19 labelled test plates | **68%** (13 of 19) | 1 not detected, 5 misread or incomplete |
| Which stage fails | Stage-by-stage check | Detector box, the dataset's own box and 3x enlargement compared | OCR was the bottleneck: even the dataset boxes gave 27 of 39 and 0 of 19 | Look-alikes such as G and 6 are still confused |
| Perspective correction | Evaluated, not adopted | 72 development plates | 35 of 43 and 24 of 29, against 36 and 27 for leveling alone | Could help with much sharper images |
| Photo reader missed plates (new) | Same detector settings as video | 75 development photos | 72 found instead of 60 | |
| Words on vehicles read as plates (new) | Automatic reads need a digit | Clip with "apples" printed on a delivery box | No false vehicle any more | Plates without digits need manual entry |
| **Tracking** | | | | |
| Stable vehicle identity | Position and speed matching | Six cars, a real clip, crossing paths, two cars side by side | One track per vehicle where it was read. No reads mixed between vehicles | Built for a few plates at a time |
| Vehicle disappears and returns | Same plate within 10 s is one vehicle, later returns get a new visit | Hidden 0.4 and 0.55 s, returns after 1.3 s and 15 s | One session and one payment in every case | |
| Exit missed if the plate is briefly hidden (new) | Positions before the zone are kept as evidence | Plate hidden 0.4 s in the zone | Exit recorded. It was missed before | Needs two sightings before and two after the line |
| Entry and exit at the same time | Lanes share models and records safely | Entry lane and exit lane running together | 3 entries and 3 exits, all correct | One direction per lane. Mixed traffic in one video needs two runs |
| **Parking and billing** | | | | |
| Paid vehicle re-enters | Old session goes to review | Old and new code, same steps | Old: 2 open sessions. New: 1 | |
| Unpaid session cannot be recovered | Pending sessions can be quoted again | Payment declined, then tried again | Old: not found. New: paid, 1 payment | |
| One wrong character blocks the exit | Look-alike matching when only one session fits | Exit read as `5243LBW` for `S243LBW` | Old: no match. New: matched | Other misreads still need the manual desk |
| Unreadable frames spoil the vote | Only readable text counts | 4 good reads and 24 unreadable frames | Old: rejected, 4 of 28. New: accepted, 3 of 3 | A character misread the same way every time still wins |
| Two lanes acting at once (new) | Check and change in one locked transaction | 60 forced collisions each for entry and payment | Before: 59 duplicates each. Now: 0 | |
| Misread plate opens a second session (new) | Look-alike of an open session is refused | `S243LBW` inside, then read as `5243LBW` | 1 session, and the car can still leave | Two real plates that look alike need the manual desk |
| Full workflow | | Browser, separate database, six cars | 6 entries, 6 payments of Rs 20, 6 exits | Payments and barrier are simulated |
| **Timestamps** | | | | |
| Clock faults and wrong stays | Records use system UTC time. A stay is the difference between stored times. Jumps over 5 s during a stay are flagged | Controlled clocks: 7% slow with 2.4 s steps, 3 s back, 4 h forward, 3 h back | Stays wrong by less than 2.5 s under the fault, without adding up. Large jumps are followed and flagged. An exit before its entry is refused | While the system time itself is wrong, stays are wrong too. Jumps that happen while the app is not running cannot be noticed |
| UTC storage | One function writes all times, one reads them | All 7 time columns, plus 9 kinds of missing or malformed times | Every stored value is UTC. Unusable values are refused, and one bad record no longer breaks the page | |
| Billing across midnight and long stays | Fees use only stored UTC times | 23:58 to 00:12, overnight, New Year, leap day, 76 hours, two months, daylight saving | All correct. 40,000 random stays gave the same fee as before the change | A started minute counts, so a second can decide a fee |
| Receipt, activity and log disagree | All use the recorded time, converted once to India time | Automated tests, and a browser run with the server in New York time and the browser in London time | Same India time in all three and in the header clock | |
| **Resources** | | | | |
| Uploading during inference kept the old clip (new) | Page is drawn once when a run ends | Race forced with a delay, 8 uploads | Old logic stuck on the first upload. Now 0 of 8 | |
| Duplicate workers | A run ends when its page is gone | 3 reloads, browser closed | One pair of workers within 7 s, none after closing. It was up to 150 s before | Old and new overlap for a few seconds after a reload |
| Leaks after repeated use | Workers, videos and results released | 6 uploads; 8 analyses in one process; a 5-minute clip | 1 worker pair and 1 open video throughout. Memory grew 54 MB, 13 MB and 3 MB | The app needs about 2 GB |
| Video files left open | Reader closed with each run (PyAV, not OpenCV VideoCapture) | Open files listed after stopping | 0 open videos | |
| Models loaded again | Loaded once per server | Same sessions | 1 load | |

## Playback speed

Live mode is validated for normal playback speed (1x) only. Reliable processing at 1.5x or 2x is not claimed. All runs use the six-car clip made from still photos.

| Playback | Detector | Runs | Cars read | Exits recorded | Frames analyzed |
|---|---|---|---|---|---|
| 1x | CUDA | 3 benchmark runs | 6 of 6 each | Not counted | 188 |
| 1x | CPU | 3 benchmark runs | 6 of 6 each | Not counted | 188 |
| 1x | CUDA | 2 further runs | 6 of 6 each | 6 of 6 each | 180 to 188 |
| 2x | CUDA | 5 | 6 of 6 each | 6 of 6 each | 141 to 184 |
| 2x | CUDA, in the browser | 1 of several runs | 5 of 6 at the entry | | |
| 2x | CPU | 4 | 5 to 6 of 6 | 4 to 6 of 6 | 104 to 157 |

At higher speeds the app analyzes fewer frames per vehicle, so there are fewer chances to read a plate and to confirm that it crossed the line.

## Billing audit

The pricing policy and the fee calculation were not changed. `billing.py` and `config.py` are identical before and after this audit, and 40,000 random stays cost the same as before the clock and billing work.

**The billed stay runs from the stored entry time to the quote**, which is made directly after the plate is recognized at the exit. Payment and line crossing do not affect it. In the test, a car recognized after 70 minutes, paid after 80 and gone after 170 was charged Rs 5, the price of 70 minutes. The other moments would have cost Rs 10 and Rs 15.

| Question | Test | Result | Limitation |
|---|---|---|---|
| Are the four moments distinct? | Recognition, quote, payment and crossing at different controlled times | All four are stored separately in UTC | Quotes from before the billing history was added have no stored time |
| Does a retry use the original quote? | Payment declined, retried 5 hours later, then 5 more requests at once. Also in the browser | Original Rs 5 charged once | |
| Can something replace an unpaid quote by accident? | Repeated event, other vehicle, unreadable plate, entry lane, second decline | None of them changed it | A new reading of the same plate refreshes it. That is the confirmed rule. It includes look-alike readings, and the log now names the old and new fee |
| Is a clock-jump warning visible and tied to its car? | Clock moved 2 hours in the running app with six cars inside, then the app killed and restarted | Alert, log, receipt, activity list and billing history name the car, before and after payment, refresh and restart | Jumps while the app is closed are not noticed. While the page is idle, a jump is noticed at the next activity |
| Can an unusable time produce a charge? | Empty, malformed, without a time zone, and in the future, by every way to pay | Always refused. No fee, no payment, session stays open | The operator has to send such a session to review |
| Are simultaneous operations safe? | Racing threads, 25 cars with 5 processes, a process killed at 3 points of a payment | One charge each, shown amount equal to the recorded one. A killed payment is saved completely or not at all, and can be repeated | Payments are simulated. A real provider needs its own protection against repeats |
| What if the database is locked? | Locked for 9 s during a live run in the browser, and during both payment buttons | 6 of 6 cars charged once, in the right order | Waiting for a locked database can delay the records by some seconds |

Three faults were found and fixed: a payment event was marked as done although a locked database had refused it, so the car was never charged; a locked database caused an unhandled error behind "Retry payment" and the Manual desk; and a click arriving together with a page refresh was carried out but ended in an error message.

## Billing history and database upgrade

One table, `billing_audit`, was added for quotes and clock warnings. No existing table was changed. Pricing and fee calculation are still identical.

**Upgrade on a copy of a real database** with 11 sessions, 9 payments, 17 plate reads, 10 exit events and 2 crossings:

| Check | Result |
|---|---|
| Existing records | Every value, row number and table definition in all 5 tables identical before and after |
| Backup | Made automatically, checked, identical to the original |
| Repeated upgrade | Nothing happens. The file stays byte for byte the same and no second backup is made |
| Consistency | Integrity check and foreign keys without errors. Revenue unchanged |
| Going back | The previous version of the app opens the upgraded database, records an entry and takes a payment |

**Behavior**

| Question | Test | Result | Limitation |
|---|---|---|---|
| Does the history survive a restart? | Separate processes. Also in the browser: clock moved, app killed, restarted, page refreshed | Quotes and warnings are shown again. The warning reached the exit although the new process could not know about the jump | |
| Are several quotes for one car kept? | Three quotes, then payment and exit | All kept, each with the previous fee | |
| Can an event be saved twice? | Repeated events, 6 threads at once | One entry | Two copies of the app on one database would each report a clock jump |
| Can the history stop a payment? | Writing made to fail, table missing, outbox damaged | Quote, payment and exit complete. The entry is saved later with its original time | |
| Can an entry be lost if the app is killed before trying again? | Killed directly before and after the quote was saved, and 40 times at random moments | Before this check: yes, permanently. Now no: every saved quote had its entry, 151 of 151 were recovered, and no entry existed without its quote | If the outbox fails as well, the entry is only in memory. A kill between noticing a clock jump and the next page update can still lose that warning. Power failure was not tested |
| Is a clock jump kept while the database is locked? | Jump noticed under a lock, app restarted | Warning saved afterwards for the cars that were inside | |
| What if the database is locked? | Lock during a history update and during a quote | A history update gives up after about 1 s and is repeated. A quote that was refused leaves no entry | |
| Can entries be changed? | Update and delete attempts | Refused by the database | Protects against mistakes, not against someone with access to the file |
| What if the upgrade fails? | Backup folder blocked, error while adding the table, locked database, process killed halfway, 5 upgrades at once | Database unchanged, no half-finished backup, next attempt works. Parking and payments continue meanwhile | |

To check the tests themselves, 21 protections were removed one by one in a copy. The tests noticed all of them.

## How the reading test was kept fair

- The 58 labelled plates in `smart_parking/tools/plate_truth.json` were fixed before this work. The file's SHA-256 is unchanged: `46ca6c15c2142c0b647152d5b4e3543d47f8e7dbb9cddceebebf9bbfc5af6adc`.
- Methods were compared only on 75 other plates from the validation photos. The chosen one was then scored on the test plates.
- No rule about a country's plate format was added, although it would probably raise the score on this dataset.

- The labels were made by an AI assistant from enlarged crops, before any model was run on them. **The labels are AI-generated and have not been independently verified by a person.** The note "read by eye" inside the label file refers to the AI assistant. The file is kept unchanged on purpose.

## Remaining reading errors

11 of the 58 plates are still wrong: 4 not detected (tilted or unusual plates), 3 with a look-alike character (`G` as `6`, `Z` as `2`, `B` as `8`), 2 with an extra character and 2 misread in another way. Six of the wrong reads scored above the 0.70 confidence limit. The Manual desk is the fallback: typed entry and exit, reading from photos, and sending a session to review.

## Release checks

| Check | Command or test | Result | Limitation |
|---|---|---|---|
| Clean installation | README commands with an empty home folder, empty package cache and no inherited settings | 134 packages installed, all tests passed | Same laptop, not another computer |
| Hidden downloads | App run with the network disconnected | Both bundled models loaded, 6 of 6 plates read | |
| Newer indirect packages | `requirements.txt` against `requirements.lock.txt` | 12 indirect packages were newer, tests passed | Future versions may behave differently. The lock file gives the tested set |
| Browsers | Same 11 checks in each: loading, start, overlay, receipt, performance panel, log, pause, seek, zone editor, stop, upload | Chrome 159, Edge 159 and Firefox 162: all passed | Headless, on Windows. In Edge, playback did not start once while the laptop was overloaded. This was not reproduced, and the player now says so if it happens |
| Records under load | 25 vehicles, 5 separate processes entering, leaving and paying at once | No duplicate session, charge or exit | |
| Payment retries | Declined twice, then approved three times | Charged once | Payments are simulated |
| Returning vehicle | Three visits, one exit not seen | Three sessions, one charge each, the unseen exit sent to review | |
| Time handling | Search of the code, controlled-clock tests, and a real run with the app killed and restarted while cars were inside | Only `clock.py` reads a system clock, only `ui/clock.py` converts to local time. Six cars were billed correctly after the restart | The restart run used entries moved into the past, not a real overnight wait |
| Personal data | Search of every published file, including binary ones | A Windows user path was found inside the detector file and removed. All 355 weight tensors and the predictions on 30 photos are identical | |

## Not verified

- The 58 plate labels, by a person. They are AI-generated.
- Installation on another computer, on native Linux, or without the system libraries `libgl1` and `libglib2.0-0`. Their need was found by inspecting OpenCV, not by testing without them.
- Safari, phones and tablets.
- Accuracy on real lane footage beyond one clip with one car.
- Why the WSL clock was unstable. The kernel ran it at 90 to 95% speed and stepped it forward about 104 times an hour, from 11:08 on 28 December to 04:38 UTC on 29 December 2026. Then it stopped by itself while the same time service kept running, so an earlier guess about competing services is not supported.
