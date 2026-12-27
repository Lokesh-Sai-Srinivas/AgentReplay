"""Run this file to create agentreplay.db in the current working directory."""

from agentreplay import ExecutionContext, ReplayRuntime, Workflow

workflow = Workflow("research_workflow", version="1")


@workflow.step(name="collect_documents")
def collect_documents(context: ExecutionContext) -> dict[str, list[str]]:
    return {"documents": [f"Background on {context['topic']}", "Reliability survey"]}


@workflow.step(name="summarize")
def summarize(context: ExecutionContext) -> dict[str, str]:
    return {"summary": f"Collected {len(context['documents'])} documents about {context['topic']}."}


@workflow.step(name="analyze")
def analyze(context: ExecutionContext) -> dict[str, str]:
    return {"analysis": f"Initial analysis: {context['summary']}"}


if __name__ == "__main__":
    with ReplayRuntime(storage="agentreplay.db") as runtime:
        run = runtime.execute(
            workflow,
            inputs={"topic": "AI agent reliability"},
        )
        print(f"{run.run_id} {run.status}: {run.state['analysis']}")
