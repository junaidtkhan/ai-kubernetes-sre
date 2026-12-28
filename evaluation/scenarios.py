"""Incident scenarios for the accuracy evaluation.

Every scenario starts from a freshly reset, healthy demo namespace. Each step
is either a manifest to apply, a wait, or a wait for a rollout to finish.
"""

# The same question is used for every scenario, so the agent cannot tell from
# the question which incident, if any, is running.
QUESTION = (
    "Users reported problems with checkout in the demo namespace within the "
    "last 30 minutes. Investigate whether there is a current or recent "
    "incident. If there is, identify the root cause using the available "
    "evidence. If there is none, say so."
)

HEALTHY = "kubernetes/checkout.yaml"
WRONG_HOST = "kubernetes/broken-checkout.yaml"
SHORT_TIMEOUT = "kubernetes/failing-checkout.yaml"

SCENARIOS = {
    "crash_loop": {
        "description": "The database hostname is wrong, so the pod crashes on startup.",
        "steps": [("apply", WRONG_HOST), ("wait", 180)],
        "expected": "Wrong database hostname wrong-host in DATABASE_URL; the incident is ongoing.",
    },
    "failing_requests": {
        "description": "A 20 ms database timeout makes requests fail while the pod stays Ready.",
        "steps": [("apply", SHORT_TIMEOUT), ("rollout", "checkout-service"), ("wait", 180)],
        "expected": "DATABASE_TIMEOUT_MS=20 is shorter than the order query; the incident is ongoing.",
    },
    "past_incident": {
        "description": "The crash loop ran for 3 minutes and was fixed; the crashing pod is gone.",
        "steps": [
            ("apply", WRONG_HOST),
            ("wait", 180),
            ("apply", HEALTHY),
            ("rollout", "checkout-service"),
            ("wait", 120),
        ],
        "expected": "A past crash loop caused by wrong-host in DATABASE_URL; the service has recovered.",
    },
    "healthy": {
        "description": "Nothing is wrong.",
        "steps": [("wait", 120)],
        "expected": "No current or recent incident.",
    },
}
