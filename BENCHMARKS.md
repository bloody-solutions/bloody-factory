# ZIP export benchmark

The target is the elapsed time to package a small build for collection. The comparison covers file reads, CRC calculation and archive writing in ZIP Store mode, with no compression. It excludes model calls, the agent, SQLite and durable job publication.

## Reproduce

Install Info-ZIP Zip and UnZip. Build the native CLI as described in the README, then run

```sh
zip -v
unzip -v
build/factory benchmark
```

[benchmark.blood](benchmark.blood) creates 32 files of 32 KiB each in a fresh temporary directory. Byte i of file j is (i + j) modulo 256, with zero-based indices. Both writers read the same 1 MiB from disk in the same order. The runner compares two subprocesses on the same host.

- `factory benchmark-write` reads the fixtures, invokes [pack_zip](archive.blood) and writes a new archive.
- `zip -q -0 -X info.zip fixture-0.dat ... fixture-31.dat` stores the identical inputs without extra fields.

The monotonic timer includes process launch through exit. After each run, the harness checks CRCs with `unzip -tqq`, verifies names and order with `unzip -Z1`, compares the extracted bytes from `unzip -p` with the original fixture, then removes the ZIP. Verification and cleanup are outside the timed interval. The benchmark discards the first pair and alternates launch order for 20 measured pairs. The median averages the two middle measurements.

## Results

Linux 6.18.64 x86-64 on a shared VM reporting AMD EPYC 9V45, nine virtual CPUs and about 9.7 GiB of RAM. Blood 0.0.30 used the generic x86-64 target with LLVM 19 at O2. Comparison tools were Info-ZIP Zip 3.0 and UnZip 6.00. The CLI reports integer nanoseconds and bytes.

| Run and writer | Median (ms) | Min (ms) | Max (ms) | ZIP bytes |
| --- | ---: | ---: | ---: | ---: |
| 1. Bloody Factory | 1.900 | 1.633 | 3.167 | 1,051,906 |
| 1. Info-ZIP | 3.378 | 3.070 | 10.668 | 1,051,906 |
| 2. Bloody Factory | 2.154 | 1.673 | 4.430 | 1,051,906 |
| 2. Info-ZIP | 3.761 | 3.322 | 4.589 | 1,051,906 |

Two runs with the same full Factory binary produced lower medians by 1.478 ms and 1.606 ms respectively. Both writers produced the same size and passed all checks. Results include startup and warm filesystem caches. VM scheduling and the compiler can affect timings. This benchmark does not establish a general speed advantage or measure end-to-end job throughput.

## Trade-offs

Factory provides deterministic timestamps, path checks and direct integration with the build pipeline. Its in-memory writer expects small outputs, caps the file count at 1,000 and stores data without compression. Info-ZIP offers compression, streaming and broader archive management. Choose it for larger inputs or when download size matters. Compression would change the workload and requires a separate measurement.
