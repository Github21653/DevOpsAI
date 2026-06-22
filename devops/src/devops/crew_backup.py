import os
import time
from typing import Any
from datetime import datetime, timezone
import logging

from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai.agents.agent_builder.base_agent import BaseAgent
from crewai import LLM
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
# If you want to run a snippet of code before or after the crew starts,
# you can use the @before_kickoff and @after_kickoff decorators
# https://docs.crewai.com/concepts/crews#example-crew-class-with-decorators
load_dotenv()
console = Console()
logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[RichHandler(rich_tracebacks=True, console=console)])
logger = logging.getLogger(__name__)

from .tools import (
    ApprovalGateTool,
    ApprovalGateInput,
    ApplyFixesTool,
    CheckPermissionsTool,
    CheckScriptInjectionTool,
    CloneRepoTool,
    CommitChangesTool,
    CreateBranchTool,
    CreatePullRequestTool,
    DetectDeprecatedActionsTool,
    ExtractStackTracesTool,
    FetchWorkflowFileTool,
    FetchWorkflowLogsTool,
    FetchWorkflowRunTool,
    FormatYAMLTool,
    GenerateDiffTool,
    GenerateSecurityReportTool,
    ListWorkflowFilesTool,
    ParseLogsTool,
    ParseYAMLTool,
    PushChangesTool,
    ScanSecretsTool,
    ValidateExpressionsTool,
    ValidateMatrixTool,
    ValidateRunnerTool,
    ValidateTokenHandlingTool,
    ValidateWorkflowSchemaTool,
    ValidateYAMLTool,
    WriteWorkflowFileTool
)

def get__llm(temparature: float = 0.1) -> Any:
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "OPENROUTER_API_KEY in .env not set"
        )
    model_id = os.getenv("OPENROUTER_MODEL")
    model = f"openrouter/{model_id}"
    logger.info(f"Using model: %s temparature=%.2f", model, temparature)
    return LLM(model=model, api_key=api_key, temperature=temparature, max_tokens=4096, timeout=120,max_retries=2)


_FIX_APPROVAL_INSTRUCTION = """
 
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔐  MANDATORY HUMAN APPROVAL – DO NOT SKIP THIS STEP
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
After generating the fix you MUST call the tool `request_human_approval`
BEFORE completing this task.  Pass the following arguments:
 
  repo              = {repo}
  run_id            = {run_id}
  workflow_file     = the workflow YAML file path you fixed
  original_yaml     = the full original (broken) YAML content
  fixed_yaml        = the full proposed fixed YAML content
  unified_diff      = the unified diff string you generated
  rca_json          = root cause analysis JSON from the log analysis task
  fix_explanation_json = JSON with key "changes_made" – list every change
                         with keys: change_type, location, original, fixed, reason
  security_json     = security findings JSON (if any)
  prerequisites_md  = prerequisites markdown (if available)
 
The tool renders a rich interactive UI for the operator to review.
Act on the returned decision:
 
  "approved" or "skip" → include approved_yaml in your output, task complete.
  "edit"               → use the approved_yaml (operator-supplied), task complete.
  "rejected"           → set fixed_yaml = "" and note the rejection.
                         Do NOT proceed with file writes or PR creation.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""
 
_PR_APPROVAL_INSTRUCTION = """
 
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔐  FINAL APPROVAL BEFORE PUSH / PR  – DO NOT SKIP
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Before pushing the branch or creating the pull request, call
`request_human_approval` one final time with:
 
  repo, run_id, workflow_file     – same as before
  original_yaml, fixed_yaml       – from the approved fix task output
  unified_diff                    – from the approved fix task output
  rca_json                        – root cause analysis from earlier task
  fix_explanation_json            – the PR description as JSON changes_made
  security_json                   – validation / security report
 
Only proceed with git push and PR creation if "proceed" == true.
If "rejected" → return JSON with status "ABORTED" and do nothing.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""


@CrewBase
class Devops():
    """Devops crew"""

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    def __init__(
            self,
            repo:str,
            run_id:int | str,
            auto_fix: bool = False,
            create_pr: bool = False,
            non_interactive: bool = False
    ) -> None:
        self.repo = repo
        self.run_id = run_id
        self.auto_fix = auto_fix
        self.create_pr = create_pr
        self.non_interactive = non_interactive

        if non_interactive or auto_fix:
            os.environ["NON_INTERACTIVE"] = "1"
        self._llm = get__llm(temparature=0.1)
        self._llm_precise = get__llm(temparature=0.0)

    # Learn more about YAML configuration files here:
    # Agents: https://docs.crewai.com/concepts/agents#yaml-configuration-recommended
    # Tasks: https://docs.crewai.com/concepts/tasks#yaml-configuration-recommended
    
    # If you would like to add tools to your agents, you can learn more about it here:
    # https://docs.crewai.com/concepts/agents#agent-tools


    # ===============================================================================================
    # Agents
    # ===============================================================================================
    # @agent
    # def researcher(self) -> Agent:
    #     return Agent(
    #         config=self.agents_config['researcher'], # type: ignore[index]
    #         verbose=True
    #     )

    # @agent
    # def reporting_analyst(self) -> Agent:
    #     return Agent(
    #         config=self.agents_config['reporting_analyst'], # type: ignore[index]
    #         verbose=True
    #     )

    @agent
    def pipeline_failure_detection_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["pipeline_failure_detection_agent"],  # type: ignore[index]
            llm = self._llm,
            tools = [
                FetchWorkflowRunTool(),
                FetchWorkflowLogsTool(),
                ParseLogsTool(),
                ExtractStackTracesTool(),
            ],
            verbose=True,
            allow_delegation=False,
            max_iter = 5,
            memory = True
        )
    
    @agent
    def log_analysis_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["log_analysis_agent"],
            llm = self._llm,
            tools = [ParseLogsTool(), ExtractStackTracesTool()],
            verbose=True,
            allow_delegation=False,
            max_iter=5,
            memory = True
        )
    
    @agent
    def workflow_analyzer_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["workflow_analyzer_agent"],
            llm = self._llm,
            tools = [
                FetchWorkflowFileTool(),
                ParseYAMLTool(),
                ValidateWorkflowSchemaTool(),
                DetectDeprecatedActionsTool(),
                ValidateExpressionsTool(),
                CheckPermissionsTool(),
                ValidateRunnerTool(),
                ValidateMatrixTool(),
                ListWorkflowFilesTool()
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=5,
            memory=True
        )
    
    @agent
    def fix_generator_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["fix_generator_agent"],
            llm = self._llm_precise,
            tools = [
                ParseYAMLTool(),
                ApplyFixesTool(),
                DetectDeprecatedActionsTool(),
                FormatYAMLTool(),
                GenerateDiffTool(),
                FetchWorkflowFileTool(),
                ApprovalGateTool()
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=15,
            memory=True
        )
    
    @agent
    def prerequisite_detection_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["prerequisite_detection_agent"],
            llm = self._llm,
            tools = [
                ParseYAMLTool(), FetchWorkflowFileTool(), ListWorkflowFilesTool()
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=5,
            memory=True
        )
    
    @agent
    def validation_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["validation_agent"],
            llm = self._llm_precise,
            tools = [
                ValidateYAMLTool(),
                ValidateWorkflowSchemaTool(),
                ValidateExpressionsTool(),
                CheckPermissionsTool(),
                ValidateRunnerTool(),
                ScanSecretsTool(),
                CheckScriptInjectionTool(),
                ValidateTokenHandlingTool(),
                GenerateSecurityReportTool()
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=5,
            memory=True
        )
    
    @agent
    def github_integration_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["github_integration_agent"],
            llm = self._llm,
            tools = [
                CloneRepoTool(),
                CreateBranchTool(),
                WriteWorkflowFileTool(),
                ListWorkflowFilesTool(),
                CommitChangesTool(),
                PushChangesTool(),
                CreatePullRequestTool(),
                FetchWorkflowFileTool(),
                ApprovalGateTool()
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=12,
            memory=False
        )
    
    @agent
    def orchestrator_agent(self) -> Agent:
        return Agent(
            config = self.agents_config["orchestrator_agent"],
            llm = self._llm,
            tools = [
                FetchWorkflowRunTool(),
                ParseYAMLTool(),
                GenerateDiffTool(),
            ],
            verbose=True,
            allow_delegation=False,
            max_iter=15,
            memory=True
        )
    
    # To learn more about structured task outputs,
    # task dependencies, and task callbacks, check out the documentation:
    # https://docs.crewai.com/concepts/tasks#overview-of-a-task

    # ===============================================================================================
    # Tasks
    # ===============================================================================================

    # @task
    # def research_task(self) -> Task:
    #     return Task(
    #         config=self.tasks_config['research_task'], # type: ignore[index]
    #     )

    # @task
    # def reporting_task(self) -> Task:
    #     return Task(
    #         config=self.tasks_config['reporting_task'], # type: ignore[index]
    #         output_file='report.md'
    #     )

    @task
    def detect_pipeline_failure_task(self) -> Task:
        return Task(
            config = self.tasks_config["detect_pipeline_failure_task"],
            agent = self.pipeline_failure_detection_agent(),
            output_file = "outputs/01_failure_context.json"
        )

    @task
    def analyze_logs_task(self) -> Task:
        return Task(
            config = self.tasks_config["analyze_logs_task"],
            agent = self.log_analysis_agent(),
            context = [self.detect_pipeline_failure_task()],
            output_file = "outputs/02_root_cause_analysis.json"
        )    

    @task
    def analyze_workflow_task(self) -> Task:
        return Task(
            config = self.tasks_config["analyze_workflow_task"],
            agent = self.workflow_analyzer_agent(),
            context = [self.detect_pipeline_failure_task(), self.analyze_logs_task()],
            output_file = "outputs/03_workflow_analysis.json"
        )
    
    @task
    def generate_fix_task(self) -> Task:
        """Fix generation task with approval gate instruction injected."""
        cfg = dict(self.tasks_config["generate_fix_task"])  # type: ignore[index]
        cfg["description"] = cfg.get("description", "") + _FIX_APPROVAL_INSTRUCTION.format(
            repo=self.repo, run_id=self.run_id
        )
        return Task(
            config=cfg,
            agent=self.fix_generator_agent(),
            context=[self.analyze_logs_task(), self.analyze_workflow_task()],
            output_file="outputs/04_generated_fix.json",
        )

    @task
    def detect_prerequisites_task(self) -> Task:
        return Task(
            config=self.tasks_config["detect_prerequisites_task"],  # type: ignore[index]
            agent=self.prerequisite_detection_agent(),
            context=[self.analyze_workflow_task(), self.analyze_logs_task()],
            output_file="outputs/05_prerequisites_guide.md",
        )

    @task
    def validate_fix_task(self) -> Task:
        return Task(
            config=self.tasks_config["validate_fix_task"],  # type: ignore[index]
            agent=self.validation_agent(),
            context=[self.generate_fix_task(), self.analyze_workflow_task()],
            output_file="outputs/06_validation_report.json",
        )

    @task
    def integrate_github_task(self) -> Task:
        """GitHub integration task with a second approval gate before PR push."""
        cfg = dict(self.tasks_config["integrate_github_task"])  # type: ignore[index]
        cfg["description"] = cfg.get("description", "") + _PR_APPROVAL_INSTRUCTION
        return Task(
            config=cfg,
            agent=self.github_integration_agent(),
            context=[self.generate_fix_task(), self.validate_fix_task()],
            output_file="outputs/07_github_integration.json",
        )

    @task
    def orchestrate_remediation_task(self) -> Task:
        last_ctx = (
            self.integrate_github_task() if self.create_pr
            else self.validate_fix_task()
        )
        return Task(
            config=self.tasks_config["orchestrate_remediation_task"],  # type: ignore[index]
            agent=self.orchestrator_agent(),
            context=[
                self.detect_pipeline_failure_task(),
                self.analyze_logs_task(),
                self.analyze_workflow_task(),
                self.generate_fix_task(),
                self.detect_prerequisites_task(),
                self.validate_fix_task(),
                last_ctx,
            ],
            output_file="outputs/08_final_remediation_report.md",
        )

    @crew
    def crew(self) -> Crew:
        """Creates the Devops crew"""
        # To learn how to add knowledge sources to your crew, check out the documentation:
        # https://docs.crewai.com/concepts/knowledge#what-is-knowledge

        return Crew(
            agents=self.agents, # Automatically created by the @agent decorator
            tasks=self.tasks, # Automatically created by the @task decorator
            process=Process.sequential,
            verbose=True,
            # process=Process.hierarchical, # In case you wanna use that instead https://docs.crewai.com/how-to/Hierarchical/
        )

    def run(self) -> str:
        """
        Execute the full remediation pipeline.
        Called by webhook_server.py and poller.py via:
            result = await loop.run_in_executor(None, crew.run)
        """
        console.rule("[bold blue]🚀  DevOps Remediation System[/bold blue]")
        console.print(f"  [cyan]Repo:[/cyan]           {self.repo}")
        console.print(f"  [cyan]Run ID:[/cyan]         {self.run_id}")
        console.print(f"  [cyan]Create PR:[/cyan]      {self.create_pr}")
        console.print(f"  [cyan]Auto-approve:[/cyan]   {self.non_interactive or self.auto_fix}")
        console.rule()
 
        t0 = time.time()
        # inputs = {"repo": self.repo, "run_id": str(self.run_id)}
        inputs={
            "repo": self.repo, 
            "run_id": str(self.run_id),
            "timestamp": datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"),
        }
        # import os
        # tasks_path = os.path.join(os.path.dirname(__file__), "config", "tasks.yaml")
        # with open(tasks_path, encoding="utf-8") as f:
        #     raw = f.read()
        # try:
        #     raw.format_map(inputs)
        # except KeyError as e:
        #     key = str(e).strip("'")
        #     for i, line in enumerate(raw.splitlines(),1):
        #         if "{" + key + "}" in line:
        #             print(f"BAD PLACEHOLDER {{{key}}} at tasks.yaml line {i}: {line.strip()}")
        #     raise

        result = self.crew().kickoff(
            inputs=inputs
        )
        elapsed = time.time() - t0
        console.rule(f"[bold green]✅  Done in {elapsed:.1f}s[/bold green]")
        return str(result)
 
    def run_dry(self) -> str:
        """
        Analysis-only dry run — no file writes, no PR, approval gate silent.
        Called by: python main.py run --repo X --run-id Y --dry-run
        """
        console.print("[yellow]⚡  Dry-run mode — analysis only, no changes applied[/yellow]")
        os.environ["NON_INTERACTIVE"] = "1"
 
        dry_tasks = [
            self.detect_pipeline_failure_task(),
            self.analyze_logs_task(),
            self.analyze_workflow_task(),
            self.generate_fix_task(),
            self.detect_prerequisites_task(),
            self.validate_fix_task(),
            self.orchestrate_remediation_task(),
        ]
        dry_agents = [
            self.pipeline_failure_detection_agent(),
            self.log_analysis_agent(),
            self.workflow_analyzer_agent(),
            self.fix_generator_agent(),
            self.prerequisite_detection_agent(),
            self.validation_agent(),
            self.orchestrator_agent(),
        ]
 
        dry_crew = Crew(
            agents=dry_agents,
            tasks=dry_tasks,
            process=Process.sequential,
            verbose=True,
            max_rpm=10,
        )
        result = dry_crew.kickoff(
            inputs={
                "repo": self.repo, 
                "run_id": str(self.run_id), 
                "timestamp": datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"),
            }
        )
        return str(result)
 
 
# ---------------------------------------------------------------------------
# Backward-compatibility alias
# Keeps any existing code that references `Devops` working unchanged.
# ---------------------------------------------------------------------------
Devops = Devops        