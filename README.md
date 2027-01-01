# SSEBench

[![CI](https://github.com/42-b3yond-6ug/ssebench/actions/workflows/ci.yml/badge.svg)](https://github.com/42-b3yond-6ug/ssebench/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/ssebench)](https://pypi.org/project/ssebench/)
[![Docs](https://img.shields.io/badge/docs-ssebench.b3yond.ai-blue)](https://ssebench.b3yond.ai)
[![Demo](https://img.shields.io/badge/demo-ssebench--demo.b3yond.ai-orange)](https://ssebench-demo.b3yond.ai)
[![License](https://img.shields.io/badge/license-Apache--2.0-green)](LICENSE)

Reinforcement-learning environments and a benchmark for AI coding agents on
real security vulnerabilities, with verifiable rewards.

Every task is a publicly disclosed bug in an open-source project, paired with
its upstream fix and packaged as a Docker environment. SSEBench drops an agent
into the container with the vulnerable source tree, lets it work, and grades
the patch it leaves behind: does the project still build, does the proof of
concept stop reproducing, and do the project's tests pass, including the tests
that came with the upstream fix? The grade comes from running code, and nothing
the agent can reach reveals the fix or changes how it is graded
([integrity model](https://ssebench.b3yond.ai/concepts/integrity)).

That is the default [task kind](https://ssebench.b3yond.ai/concepts/task-kinds),
`repair`. An agent can also be asked to write a proof of concept (`exploit`) or
to report the bug (`detect`, scored by comparing the locations it names with the
reference's, or by a judge model), and the
[hint level](https://ssebench.b3yond.ai/concepts/hint-levels) sets how much of
the bug report it is given.

- **55 tasks** in the pilot dataset: 27 Go, 20 C, 8 Rust. The framework also
  runs C#, Java, JavaScript, Python and TypeScript tasks.
- **Any agent, any model:** Claude Code, Codex, OpenCode, pi or your own harness,
  against any model behind a LiteLLM proxy.
- **A web UI** to launch runs and watch them live: the agent dialog, the diff,
  a terminal into the container, and the grade.

![pi with glm-5.3-flash repairing gjson-196-bf4efcb in the SSEBench web UI: the agent dialog, its patch, which matches the upstream fix, and the passing grade](docs/public/images/readme-run.png)

## Try it

To look before installing anything,
**[ssebench-demo.b3yond.ai](https://ssebench-demo.b3yond.ai)** shows finished
runs of Claude Code, Codex and OpenCode on six pilot tasks: each agent's dialog,
its patch next to the upstream fix, the grade, and a note on why a failed run
failed.

To run it yourself, with Docker and [uv](https://docs.astral.sh/uv/), and no API key:

```sh
mkdir ssebench-work && cd ssebench-work
uvx ssebench init
uvx ssebench demo up    # grades a task's known fix; the run is then in the web UI at http://127.0.0.1:3001
```

[Try SSEBench](https://ssebench.b3yond.ai/getting-started/try) continues with a
real agent and model; [Quickstart](https://ssebench.b3yond.ai/getting-started/quickstart)
sets up a clone of this repository.

## Documentation

Everything else is at **[ssebench.b3yond.ai](https://ssebench.b3yond.ai)**:

- [What is SSEBench?](https://ssebench.b3yond.ai/getting-started/introduction)
- [Architecture](https://ssebench.b3yond.ai/concepts/architecture) and the
  [grading pipeline](https://ssebench.b3yond.ai/concepts/grading)
- Add an [agent](https://ssebench.b3yond.ai/guides/add-an-agent),
  a [model](https://ssebench.b3yond.ai/guides/add-a-model) or
  a [task](https://ssebench.b3yond.ai/guides/add-a-task)
- [The pilot dataset](https://ssebench.b3yond.ai/dataset/pilot)
- [Deployment](https://ssebench.b3yond.ai/deployment/host)

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md), and please follow the
[Code of Conduct](CODE_OF_CONDUCT.md). Report security issues, including ways
for an agent to reach the reference answer, privately as described in
[SECURITY.md](SECURITY.md).

## Contributors

SSEBench was built by (in alphabetical order by family name):

- [Dang (midas) Le](https://github.com/lkmidas)
- [Nguyễn Anh Khoa](https://github.com/nganhkhoa)
- [Wenxuan Shi](https://github.com/whexy)
- [Xinyu Xing](https://github.com/xxy83)
- [Dongpeng Xu](https://github.com/dongpengxu)

## Citation

If you use SSEBench in your research, please cite it:

```bibtex
@misc{ssebench,
  title        = {SSEBench},
  author       = {{The SSEBench authors}},
  year         = {2026},
  howpublished = {\url{https://github.com/42-b3yond-6ug/ssebench}}
}
```

## License

- Code is licensed under the [Apache License 2.0](LICENSE). See also
  [NOTICE](NOTICE).
- Task material written for the pilot dataset (configurations, scripts, PoCs,
  reports and tests) is licensed under
  [CC BY 4.0](datasets/pilot/LICENSE).
- Upstream source code, patches and tests included in the dataset keep their
  original licenses; see [THIRD_PARTY.md](datasets/pilot/THIRD_PARTY.md).
