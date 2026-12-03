"""Composition root — wires up all dependencies."""

from __future__ import annotations

from dataclasses import dataclass

from backend.brain import Brain
from backend.brain.authorizer import Authorizer
from backend.brain.dynamic import (
    AssessEditorial,
    ClassifyInbox,
    ClassifyTeaching,
    TechSupport,
)
from backend.brain.dynamic.query_db import QueryDB
from backend.brain.react import conversation_handler
from backend.brain.router import Router
from backend.brain.tool import register_tool
from backend.brain.tools import (
    make_budget_tool,
    make_cloudflare_tool,
    make_code_tool,
    make_contractors_tool,
    make_get_invoices_tool,
    make_goals_tool,
    make_health_tool,
    make_invoice_tool,
    make_permissions_tool,
    make_query_db_tools,
    make_search_tool,
    make_subscribers_tool,
    make_support_tool,
    make_teach_tool,
    make_user_tool,
    make_web_scrape_tool,
    make_web_search_tool,
    make_yandex_metrica_tool,
)
from backend.commands.bank.parse_statement import ParseBankStatement
from backend.commands.bank.parse_tbank_statement import ParseTBankStatement
from backend.commands.budget.compute import ComputeBudget
from backend.commands.draft_support import TechSupportHandler
from backend.commands.invoice.batch import GenerateBatchInvoices
from backend.commands.invoice.generate import GenerateInvoice
from backend.commands.process_inbox import InboxWorkflow
from backend.commands.run_code import _set_retriever
from backend.commands.support_agent import SupportAgent
from backend.config import (
    REDEFINE_RO_DB_HOST,
    REDEFINE_RO_DB_NAME,
    REDEFINE_RO_DB_PASS,
    REDEFINE_RO_DB_PORT,
    REDEFINE_RO_DB_USER,
    REDEFINE_RW_DB_PASS,
    REDEFINE_RW_DB_USER,
    REDEFINE_SSH_HOST,
    REDEFINE_SSH_KEY_PATH,
    REDEFINE_SSH_USER,
    REPUBLIC_RO_DB_HOST,
    REPUBLIC_RO_DB_NAME,
    REPUBLIC_RO_DB_PASS,
    REPUBLIC_RO_DB_PORT,
    REPUBLIC_RO_DB_USER,
    REPUBLIC_RW_DB_PASS,
    REPUBLIC_RW_DB_USER,
    REPUBLIC_SSH_HOST,
    REPUBLIC_SSH_KEY_PATH,
    REPUBLIC_SSH_USER,
)
from backend.infrastructure.gateways.airtable_gateway import AirtableGateway
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.gateways.cloudflare_gateway import CloudflareGateway
from backend.infrastructure.gateways.docs_gateway import DocsGateway
from backend.infrastructure.gateways.drive_gateway import DriveGateway
from backend.infrastructure.gateways.email_gateway import EmailGateway
from backend.infrastructure.gateways.embedding_gateway import EmbeddingGateway
from backend.infrastructure.gateways.query_gateway import LocalQueryGateway, QueryGateway
from backend.infrastructure.gateways.redefine_gateway import RedefineGateway
from backend.infrastructure.gateways.republic_gateway import RepublicGateway
from backend.infrastructure.gateways.yandex_metrica_gateway import YandexMetricaGateway
from backend.infrastructure.memory.memory_service import MemoryService
from backend.infrastructure.memory.retriever import KnowledgeRetriever
from backend.infrastructure.repositories.postgres import DbGateway
from backend.infrastructure.repositories.postgres.readonly_role import readonly_dsn


def create_db() -> DbGateway:
    db = DbGateway()
    db.init_schema()
    return db



def create_knowledge_retriever() -> KnowledgeRetriever:
    db = create_db()
    embed = EmbeddingGateway()
    return KnowledgeRetriever(db=db, embed=embed)


def create_compute_budget() -> ComputeBudget:
    return ComputeBudget(republic_gw=RepublicGateway(), redefine_gw=RedefineGateway())


def create_generate_batch_invoices() -> GenerateBatchInvoices:
    gen = GenerateInvoice(docs_gw=DocsGateway(), drive_gw=DriveGateway())
    return GenerateBatchInvoices(republic_gw=RepublicGateway(), gen_invoice=gen)


def create_memory_service() -> MemoryService:
    db = create_db()
    embed = EmbeddingGateway()
    retriever = KnowledgeRetriever(db=db, embed=embed)
    return MemoryService(db=db, embed=embed, retriever=retriever)


def create_parse_bank_statement() -> ParseBankStatement:
    return ParseBankStatement(airtable_gw=AirtableGateway())


def create_parse_tbank_statement() -> ParseTBankStatement:
    return ParseTBankStatement(airtable_gw=AirtableGateway())


def _try_add_gateway(  # noqa: PLR0913
    gateways: dict[str, QueryGateway], name: str,
    ssh_host: str, ssh_user: str, ssh_key_path: str,
    db_host: str, db_port: int, db_name: str, db_user: str, db_pass: str,
) -> None:
    gw = QueryGateway(
        ssh_host=ssh_host, ssh_user=ssh_user, ssh_key_path=ssh_key_path,
        db_host=db_host, db_port=db_port, db_name=db_name,
        db_user=db_user, db_pass=db_pass, name=name,
    )
    if gw.available:
        gateways[f"{name}_db"] = gw


def create_query_gateways() -> dict[str, QueryGateway]:
    """Create query gateways for available external DBs."""
    gateways: dict[str, QueryGateway] = {}
    _try_add_gateway(
        gateways, "republic",
        REPUBLIC_SSH_HOST, REPUBLIC_SSH_USER, REPUBLIC_SSH_KEY_PATH,
        REPUBLIC_RO_DB_HOST, REPUBLIC_RO_DB_PORT, REPUBLIC_RO_DB_NAME,
        REPUBLIC_RO_DB_USER, REPUBLIC_RO_DB_PASS,
    )
    _try_add_gateway(
        gateways, "redefine",
        REDEFINE_SSH_HOST, REDEFINE_SSH_USER, REDEFINE_SSH_KEY_PATH,
        REDEFINE_RO_DB_HOST, REDEFINE_RO_DB_PORT, REDEFINE_RO_DB_NAME,
        REDEFINE_RO_DB_USER, REDEFINE_RO_DB_PASS,
    )
    return gateways


def create_write_gateways() -> dict[str, QueryGateway]:
    """Writing connections for support fixes: same DBs and tunnels, separate roles."""
    gateways: dict[str, QueryGateway] = {}
    if REPUBLIC_RW_DB_USER:
        _try_add_gateway(
            gateways, "republic",
            REPUBLIC_SSH_HOST, REPUBLIC_SSH_USER, REPUBLIC_SSH_KEY_PATH,
            REPUBLIC_RO_DB_HOST, REPUBLIC_RO_DB_PORT, REPUBLIC_RO_DB_NAME,
            REPUBLIC_RW_DB_USER, REPUBLIC_RW_DB_PASS,
        )
    if REDEFINE_RW_DB_USER:
        _try_add_gateway(
            gateways, "redefine",
            REDEFINE_SSH_HOST, REDEFINE_SSH_USER, REDEFINE_SSH_KEY_PATH,
            REDEFINE_RO_DB_HOST, REDEFINE_RO_DB_PORT, REDEFINE_RO_DB_NAME,
            REDEFINE_RW_DB_USER, REDEFINE_RW_DB_PASS,
        )
    return gateways


def _by_db(gateways: dict[str, QueryGateway]) -> dict[str, QueryGateway]:
    return {name.removesuffix("_db"): gw for name, gw in gateways.items()}


@dataclass
class BrainComponents:
    brain: Brain
    inbox: InboxWorkflow
    memory: MemoryService
    db: DbGateway
    retriever: KnowledgeRetriever
    llm: ClaudeGateway


def _create_infrastructure(redefine_gw) -> tuple[DbGateway, ClaudeGateway, EmbeddingGateway, KnowledgeRetriever, MemoryService]:
    db = create_db()
    llm = ClaudeGateway()
    embed = EmbeddingGateway()
    retriever = KnowledgeRetriever(db=db, embed=embed, redefine=redefine_gw)
    memory = MemoryService(db=db, embed=embed, retriever=retriever)
    return db, llm, embed, retriever, memory


def _create_genai_instances(llm, db, embed, retriever) -> dict:
    return {
        "classify_teaching": ClassifyTeaching(llm, db, embed),
        "tech_support": TechSupport(llm, retriever, db),
        "inbox_classify": ClassifyInbox(llm, retriever),
        "editorial_assess": AssessEditorial(llm, retriever),
    }


def _agent_db_gateway() -> LocalQueryGateway:
    """The bot's own database for agent_db, as the read-only role agent_ro — never as the owner.

    Without AGENT_RO_DB_PASSWORD there is no DSN, the gateway is not available and the tool is not registered.
    """
    return LocalQueryGateway(readonly_dsn(), name="agent")


def _create_query_db_map(llm, query_gateways, db) -> dict:
    query_db_map: dict = {}
    for name, gw in query_gateways.items():
        domain = name.removesuffix("_db")
        query_db_map[name] = QueryDB(llm, gw, db, schema_domain=f"{domain}_db")
    own_db_gw = _agent_db_gateway()
    if own_db_gw.available:
        query_db_map["agent_db"] = QueryDB(llm, own_db_gw, db, schema_domain="agent_db")
    return query_db_map


def _register_tools(genai, memory, retriever, query_db_map, llm, db, redefine_gw) -> None:  # noqa: PLR0913
    _register_core_tools(genai, memory, retriever, llm, db)
    _register_domain_tools(query_db_map)
    if redefine_gw:
        register_tool(make_subscribers_tool(redefine_gw))
    _register_optional_analytics()


def _register_core_tools(genai, memory, retriever, llm, db) -> None:
    register_tool(make_teach_tool(genai["classify_teaching"], memory, llm))
    register_tool(make_search_tool(retriever))
    register_tool(make_web_search_tool(llm))
    register_tool(make_web_scrape_tool())
    register_tool(make_support_tool(genai["tech_support"]))
    register_tool(make_user_tool(db, llm))
    _set_retriever(retriever)
    register_tool(make_code_tool())
    register_tool(make_health_tool())
    register_tool(make_permissions_tool(db))
    register_tool(make_goals_tool(db, llm))
    register_tool(make_contractors_tool())


def _register_domain_tools(query_db_map) -> None:
    gen_invoice = GenerateInvoice(docs_gw=DocsGateway(), drive_gw=DriveGateway())
    register_tool(make_invoice_tool(gen_invoice))
    register_tool(make_get_invoices_tool())
    compute_budget = ComputeBudget(republic_gw=RepublicGateway(), redefine_gw=RedefineGateway())
    register_tool(make_budget_tool(compute_budget))
    for tool in make_query_db_tools(query_db_map):
        register_tool(tool)


def _register_optional_analytics() -> None:
    ym_gw = YandexMetricaGateway()
    if ym_gw.available:
        register_tool(make_yandex_metrica_tool(ym_gw))
    cf_gw = CloudflareGateway()
    if cf_gw.available:
        register_tool(make_cloudflare_tool(cf_gw))


def _create_inbox_workflow(llm, db, retriever, genai, query_gateways) -> InboxWorkflow:
    agent = SupportAgent(
        llm, db, retriever,
        read_gws=_by_db(query_gateways), write_gws=_by_db(create_write_gateways()),
    )
    return InboxWorkflow(
        tech_support=TechSupportHandler(llm=llm, agent=agent, db=db), email_gw=EmailGateway(), db=db,
        classifier=genai["inbox_classify"], assessor=genai["editorial_assess"],
    )


def create_brain() -> BrainComponents:
    """Wire up Brain with all tools. Returns shared components."""
    query_gateways = create_query_gateways()
    db, llm, embed, retriever, memory = _create_infrastructure(query_gateways.get("redefine_db"))
    retriever.embed_missing_in_background()
    genai = _create_genai_instances(llm, db, embed, retriever)
    query_db_map = _create_query_db_map(llm, query_gateways, db)
    _register_tools(genai, memory, retriever, query_db_map, llm, db, query_gateways.get("redefine_db"))
    conv_handler = conversation_handler(llm, db, retriever)
    inbox_workflow = _create_inbox_workflow(llm, db, retriever, genai, query_gateways)
    authorizer = Authorizer(db)
    router = Router(llm)
    return BrainComponents(
        brain=Brain(authorizer, router, conversation_fn=conv_handler),
        inbox=inbox_workflow,
        memory=memory,
        db=db,
        retriever=retriever,
        llm=llm,
    )
