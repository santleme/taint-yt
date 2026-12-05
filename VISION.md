# TaintYT Vision

> TaintYT turns a request for model-training data into the smallest clean, validated dataset that achieves the desired training result, using relevant segments from real YouTube videos and an interface AI agents can call.

## Why TaintYT exists

The project's first user is its creator: someone who trains LLMs and other models and repeatedly runs into the difficulty of finding or building datasets for a specific task. Useful data is often missing, scattered, or expensive to prepare. YouTube contains a large range of real situations, including naturally imperfect recordings, but finding the right moments and turning them into dependable training data takes substantial work.

TaintYT exists to make that process practical: start with the data a model needs, find relevant videos, understand their contents, and return the portions that are useful for training.

## What the product is

TaintYT is a focused open-source data tool that Claude, Codex, and other AI agents can call through a native integration. In product role, it is like Firecrawl for a specific job: an agent delegates source discovery and extraction to a specialized tool. TaintYT applies that pattern to YouTube video and dataset creation.

The intended flow is:

1. A person tells their AI agent what model or task they need training data for.
2. The agent asks TaintYT to find relevant YouTube videos.
3. TaintYT analyzes the video content and timing to locate the useful segments, rather than returning only search results or whole videos.
4. TaintYT assembles the requested data into a clean, tested, ready-to-use dataset package, with enough source and processing information to inspect where examples came from.

The exact integration protocol and dataset formats are open product decisions. The product direction is an agent-callable capability, not a separate general-purpose AI assistant.

## North star: the smallest dataset that preserves the result

The central ambition is to find the smallest set of examples that produces the same desired training result. Reducing download volume, time, and cost is useful, but the defining measure is how much task-relevant data is needed to achieve the outcome.

“The same result” must eventually be defined for a particular task and measured against a suitable evaluation. Until that is possible, TaintYT should treat compactness as a goal to validate, make its selection evidence inspectable, and avoid claiming that a dataset is optimal without evidence.

## Principles

- **Solve the data problem first.** The deliverable is a useful dataset, not a model-training framework or an impressive video analysis by itself.
- **Make it agent-native.** Existing agents should be able to request and use TaintYT as a focused capability.
- **Find moments, not just videos.** Understand video contents and timing well enough to return the portions relevant to the requested task.
- **Optimize for information, not volume.** Prefer examples that contribute to the requested training outcome; preserve useful variation and edge cases when they matter to that outcome.
- **Ship clean, tested data.** Dataset packages should be organized, validated, and supported by a strong test suite.
- **Keep evidence attached.** Preserve source and processing provenance, and distinguish machine-generated suggestions from confirmed labels. Record natural data conditions instead of silently treating them as errors or ground truth.
- **Stay focused and open source.** Build a polished, understandable tool for this specific job, in the spirit of small, focused open-source projects such as tinygrad.

## Who it is for

The creator and model trainer is the first user. The broader audience is people who train models and want an AI agent to help them create task-specific datasets without manually searching through and preparing hours of video. They do not need to identify as researchers.

## What success looks like

- A person can describe the training need to an AI agent, which can call TaintYT and receive a usable dataset package.
- The package contains the relevant video portions and task-appropriate data, is clean and tested, and can be traced back to its sources.
- For tasks with a measurable evaluation, experiments show whether a smaller curated set preserves the desired result compared with a larger or less targeted set.
- The project remains a focused, polished open-source tool that other agents can integrate.

## Decisions to validate as the product develops

- How to describe a task and request the data it needs.
- Which agent integration to support first, and the stable contract it should expose.
- Which dataset formats, annotations, and quality checks best serve each task.
- How to measure “the same result” and when the selected dataset is small enough.
- How the source adapter should balance metadata discovery, captions, and video acquisition.
