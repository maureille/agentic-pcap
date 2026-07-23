# Mirrored Gemma 4 chat templates

These files are retained locally because the vLLM launch commands in
`config/benchmark_orchestrator.json` refer to them. They are byte-for-byte
mirrors of third-party Apache-2.0 sources, not original MIT-licensed code from
this repository.

| File | Pinned source | SHA-256 |
|---|---|---|
| `custom_pub_chat_template_gemma4.jinja` | [jscott3201 Gist revision `0b7d5b52`](https://gist.githubusercontent.com/jscott3201/ad69c4ffbd79f18b11a0f6a94c94fadf/raw/0b7d5b52e9beed4997b0e65b6366e21d616fbd64/custom_pub_chat_template_gemma4.jinja) | `b20f7b8784dbbcccf9f8ecf5d695578c1ec64693ce500b03faebfe8ba3dca8f9` |
| `tool_chat_template_gemma4.jinja` | [vLLM commit `58b2e896`](https://github.com/vllm-project/vllm/blob/58b2e896423ffb255fa8b3a2c6b283dd99d7dbad/examples/tool_chat_template_gemma4.jinja) | `afdbb2abe3667ccde95cc2f86919f05370339399bab5f750950a4390523b8927` |

The applicable Apache License 2.0 text is in
`LICENSES/Apache-2.0.txt`.