# Task -1 read-only probe evidence

- local branch/head/status: `main`, `5c3e41ab5e2b2694fdadab01c6a1c8f09b73a135`, clean
- remote URL: `https://github.com/MengerWen/sirui-quant-research.git`
- plan SHA-256: `a872996feaf33cddbb5f3bccdaca632c0b97afd5b96f76ba9684d420605a329e`
- registry file SHA-256: `56a87e4a6db5b9e05d565f05e8ecf88a28783c67bcdedd4c154aa00549aade3b`
- expanded registry: 495 total, 490 formal, 5 diagnostic; projection-only selection 130 and the three extra rows are ctrl01/02/03 total; correct metadata selection is 127 with layers 47/4/28/12/36
- server checkout: `main@f2bd015f7b72fb6162d4c113b6163c25827061f2`, clean, no matching heavy task
- source result: complete, SHA-256 `cd8b909eb074cbd83ba22fcffacee2b53419e3d9ec90377a0f093392e6fa9285`
- interval: accepted, 354 trading dates, SHA-256 `8d9896c298984342be8df3a4116fab0e9cb142b8addd929d300f5e757f743a2f`
- environment: CPython 3.14.4 and exact core versions listed in the audit; LightGBM/XGBoost/Torch/SHAP absent
- CLI help: the three reuse validators and `run_guarded.py` match PLAN §14.1/16.5/16.6
- probe exit codes: repository/loader/CLI probes 0; first source schema probe 1 due CRLF on the final Bash path and incorrect exploratory jq field guesses; corrected literal probe 0. The failed probe is retained as renderer evidence and did not modify source.
