# P130 preview release diagnostics

The b30 field test on 2026-12-07 showed moving Entrance video. Home
Assistant logged a preview RELEASE timeout about 6.1 seconds after the
client closed, with all four rejected-response flags false. The camera
became unavailable and the preview reservation remained. No capture of
this exact test was located in the checked CT120 directories.

The b31 diagnostic candidate adds counts of matching control frames seen,
frames rejected by sequence checks, ACK frames queued, and ACK frames
accepted by the local transport. On RELEASE timeout the native helper
emits the counts, and Home Assistant logs them for the current process
and preview generation. Local transport acceptance cannot establish
receipt by the peer. The RELEASE proof and reservation conditions remain
the same as in b30.

Native binaries from the two offline builds matched SHA-256
87f650fa0f01865ba8d728b2a01dedfe224879eefc20f8d2bc3d67b3bb6dbf91.
The offline native harness covered a blocked write, a duplicate, and one
subsequent flush. All 615 Mini App tests passed, including a listener test
that checks diagnostic logging and the uncertain terminal state.
The install ZIP verified all 74 component files and had SHA-256
1cfe504dc9a176693935222e90fe04f71f0d7c87aee578c599dd9814dcdb0c5f.

Home Assistant still runs b30. A read-only check on 2026-12-08 found the
reservation created by the failed b30 preview still present. A new
physical preview requires supported recovery or independent evidence that
the prior remote session ended. Treat this candidate as diagnostics until
field evidence identifies the cause of the missing RELEASE response.

The P116 R26 media lease analysis records cessation of upstream video at
34.9 seconds in R25 and near 35 seconds in an earlier official-app
capture. It classifies a device-side media lease as plausible. Use 36
seconds from the last preview control activity as a minimum waiting
interval for manual investigation. These measurements do not establish
an upper bound for remote ownership or authorize automatic recovery.
