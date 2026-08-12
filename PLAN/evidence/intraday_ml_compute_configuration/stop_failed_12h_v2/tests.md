# Server verification

- Revision under review: `1215e2b7759936ae9171159c0839af85e948a0cf`
- Shared venv interpreter: `/usr/bin/python3.14`
- Versions: `Python=3.14.4 numpy=2.4.6 scipy=1.18.0 scikit-learn=1.9.0 torch=2.13.0+cu130 CUDA=13.0`
- Full intraday ML regression: `........................................................................ [ 55%]
.........................................................                [100%]
129 passed in 69.20s (0:01:09)`
- Tree mixed canary: 30/30 terminal results; 24 complete and 6 explicit AdaBoost contract failures.
- Tree mixed wall/CPU/effective cores: 7328.910046s / 38677.653438s / 5.277409.
- The active RF guard scope recorded high=max=oom=oom_kill=0 and swap=0.
