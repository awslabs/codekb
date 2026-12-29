"""Tests for the Spring AOP annotation-handler adapter (issue #44).

Covers the pointcut shape allowlist, the accepted shapes, the refusals, the
methods left out on the annotated side, name resolution, the adapter end to
end (tools, refresh) and the build-module scoping. The relation itself
(storage, tool outputs, summarization) is covered by test_annotation_handlers.
"""

from pathlib import Path
from typing import Dict, Optional, Set, Tuple
from unittest.mock import MagicMock

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.content_hash import backfill_component_hashes
from src.analysis.refresh_orchestrator import RefreshOrchestrator, _legacy_prefix_id
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import (
    BusinessBehavior,
    ChangeType,
    FileChange,
    KnowledgeBase,
    derive_display_name,
)
from src.flow.flow_analyzer import FlowAnalyzer
from src.flow.pointcut_shapes import (
    ANNOTATION,
    EXECUTION_ANNOTATED,
    REFERENCE,
    WITHIN,
    Leaf,
    parse_pointcut,
)
from src.mcp.tools.flow_tools import _format_dependencies, _format_flow

# ── fixture sources ──────────────────────────────────────────────────────

POLICY_CHECK = """package com.example.annot;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;

@Retention(RetentionPolicy.RUNTIME)
public @interface PolicyCheck {
    String value() default "";
}
"""

TRANSFER_SERVICE = """package com.example.pay;

import com.example.annot.PolicyCheck;

public class TransferService {
    @PolicyCheck("P-17")
    public String transfer(String req) {
        return post(req);
    }

    String post(String req) {
        return req;
    }
}
"""

LEDGER_SERVICE = """package com.example.pay;

import com.example.annot.PolicyCheck;

@PolicyCheck("P-9")
public class LedgerService {
    public String settle(String req) {
        return req;
    }

    private String hidden(String req) {
        return req;
    }

    static String helper(String req) {
        return req;
    }
}
"""

# Binding-form @annotation advice plus a @within advice, as in the issue.
POLICY_ASPECT = """package com.example.aspect;

import com.example.annot.PolicyCheck;
import org.aspectj.lang.ProceedingJoinPoint;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;

@Aspect
public class PolicyAspect {
    @Around("@annotation(policyCheck)")
    public Object apply(ProceedingJoinPoint pjp, PolicyCheck policyCheck) throws Throwable {
        return pjp.proceed();
    }

    @Before("@within(com.example.annot.PolicyCheck)")
    public void applyToType() {
    }
}
"""

BASE_FILES = {
    "annot/PolicyCheck.java": POLICY_CHECK,
    "pay/TransferService.java": TRANSFER_SERVICE,
    "pay/LedgerService.java": LEDGER_SERVICE,
    "aspect/PolicyAspect.java": POLICY_ASPECT,
}

FQN = "com.example.annot.PolicyCheck"


def _aspect(advice: str, params: str = "", *, header: str = "@Aspect\npublic class PolicyAspect",
            members: str = "", imports: str = "") -> str:  # fmt: skip
    """An aspect with one advice method ``advise``."""
    return f"""package com.example.aspect;

import com.example.annot.PolicyCheck;
import org.aspectj.lang.JoinPoint;
import org.aspectj.lang.ProceedingJoinPoint;
import org.aspectj.lang.annotation.After;
import org.aspectj.lang.annotation.AfterReturning;
import org.aspectj.lang.annotation.AfterThrowing;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
import org.aspectj.lang.annotation.Pointcut;
{imports}
{header} {{
{members}
    {advice}
    public void advise({params}) {{
    }}
}}
"""


def _analyze(root: Path, files: dict[str, str], *, reverse: bool = False):
    """Write files, analyze, and build the call graph like the service does."""
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    kb = CodeAnalyzer(ComponentCatalog(None)).analyze_directory(root, "space")
    catalog = ComponentCatalog(None)
    components = sorted(kb.components, key=lambda c: str(c.file_path), reverse=reverse)
    for comp in components:
        catalog.add_component(comp)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    return kb, analyzer


def _cid(kb: KnowledgeBase, suffix: str) -> str:
    matches = [c.id for c in kb.components if c.id.endswith(suffix)]
    assert len(matches) == 1, f"{suffix!r} matched {matches}"
    return matches[0]


def _annotation_links(analyzer: FlowAnalyzer) -> dict[str, list[str]]:
    """Annotated method id -> sorted handler ids, from the relation."""
    return {
        method: sorted(handler for handler, _ in links)
        for method, links in analyzer.annotation_handlers.items()
    }


def _handlers(tmp_path: Path, files: dict[str, str], suffix: str) -> list[str]:
    """Handler method names (``Class.method``) linked from the method ending in suffix."""
    kb, analyzer = _analyze(tmp_path, files)
    method = next((c.id for c in kb.components if c.id.endswith(suffix)), None)
    return [derive_display_name(h, "java") for h in _annotation_links(analyzer).get(method, [])]


def _links(tmp_path: Path, files: dict[str, str], suffix: str = "TransferService.transfer") -> bool:
    return bool(_handlers(tmp_path, files, suffix))


def _with_aspect(aspect: str, **extra: str) -> dict[str, str]:
    return {**BASE_FILES, "aspect/PolicyAspect.java": aspect, **extra}


# ── pointcut shapes ──────────────────────────────────────────────────────


class TestPointcutShapes:
    @pytest.mark.parametrize(
        "expression,leaves",
        [
            (f"@annotation({FQN})", [(ANNOTATION, FQN)]),
            ("@annotation(check)", [(ANNOTATION, "check")]),
            (f" @within( {FQN} ) ", [(WITHIN, FQN)]),
            (f"execution(@{FQN} * *(..))", [(EXECUTION_ANNOTATED, FQN)]),
            ("checked()", [(REFERENCE, "checked")]),
            ("@annotation(a.B)|| @within(a.B) ||\n\tchecked( )",
             [(ANNOTATION, "a.B"), (WITHIN, "a.B"), (REFERENCE, "checked")]),
            ("@annotation(com.notify.and.Audit)", [(ANNOTATION, "com.notify.and.Audit")]),
        ],
    )  # fmt: skip
    def test_accepted(self, expression, leaves):
        assert parse_pointcut(expression) == tuple(Leaf(*leaf) for leaf in leaves)

    @pytest.mark.parametrize(
        "expression",
        [
            "", "!@annotation(a.B)", "@annotation(a.B) && execution(* *(..))",
            "@annotation(a.B) and execution(* *(..))", "@annotation(a.B) or @annotation(a.C)",
            "not @annotation(a.B)", "@annotation(not)", "(@annotation(a.B))", "@annotation(a.B) ||",
            "|| @annotation(a.B)", "@annotation(a.*)", "@target(a.B)", "within(a..*)",
            "execution(* *(..))", "execution(@a.B public * *(..))", "execution()", "if()",
            "Other.checked()", "checked(x)", "@annotation(a.B)\f", "@annotation(a.B) ",
            "@annotation(a.B) # c", "@annotation(a.é)",
        ],
    )  # fmt: skip
    def test_refused(self, expression):
        assert parse_pointcut(expression) is None


# ── the Spring adapter: accepted shapes ──────────────────────────────────


class TestAcceptedShapes:
    def test_binding_form_and_within_as_in_the_issue(self, tmp_path):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        transfer = _cid(kb, "TransferService.transfer")
        settle = _cid(kb, "LedgerService.settle")
        # Each link records the annotation usage's line. @within: every
        # advisable method of the annotated class, at the class annotation's
        # line; private and static methods are never advised.
        assert analyzer.annotation_handlers == {
            settle: [(_cid(kb, "PolicyAspect.applyToType"), 5)],
            transfer: [(_cid(kb, "PolicyAspect.apply"), 6)],
        }
        # The call graph holds direct calls only.
        assert analyzer._call_graph[transfer] == [(_cid(kb, "TransferService.post"), 8)]
        assert analyzer._call_graph[settle] == []

    @pytest.mark.parametrize(
        "advice,params",
        [
            (f'@Before("@annotation({FQN})")', ""),
            (f'@Before("execution(@{FQN} * *(..))")', ""),
            ('@Before("@annotation(check)")', "PolicyCheck check"),
            ('@Before("@annotation(check)")', "JoinPoint jp, PolicyCheck check"),
            ('@Before("@annotation(check)")', "JoinPoint.StaticPart sp, PolicyCheck check"),
            ('@Around("@annotation(check)")', "ProceedingJoinPoint pjp, PolicyCheck check"),
            ('@AfterReturning(pointcut = "@annotation(check)", returning = "result")',
             "JoinPoint jp, PolicyCheck check, Object result"),
            ('@AfterThrowing(value = "@annotation(check)", throwing = "e")',
             "PolicyCheck check, Exception e"),
            (f'@AfterReturning(pointcut = "@annotation({FQN})", returning = "r")', "java.lang.Object r"),
            ('@Before(value = "@annotation(c)", argNames = "c")', "PolicyCheck check"),
            ('@Before(value = "@annotation(c)", argNames = "jp, c")', "JoinPoint jp, PolicyCheck check"),
            (f'@After("@annotation(com.example.annot.Other) || @annotation({FQN})")', ""),
            (f'@Before("@annotation(com.lib.Audited) || @annotation({FQN})")', ""),
            (f'@Before("@annotation(" + "{FQN})" + "|| @within({FQN})")', ""),
            ('@Before("checked()")', ""),
            ('@Before("viaOther()")', ""),
        ],
    )  # fmt: skip
    def test_shape_links(self, tmp_path, advice, params):
        members = (
            f'    @Pointcut("@annotation({FQN})")\n    public void checked() {{\n    }}\n\n'
            '    @Pointcut("checked()")\n    void viaOther() {\n    }\n'
        )
        other = POLICY_CHECK.replace("PolicyCheck", "Other")
        files = _with_aspect(
            _aspect(advice, params, members=members), **{"annot/Other.java": other}
        )
        assert _handlers(tmp_path, files, "TransferService.transfer") == ["PolicyAspect.advise"]

    @pytest.mark.parametrize(
        "header",
        ['@Aspect("")\npublic class PolicyAspect',
         "@Aspect\npublic class PolicyAspect implements org.springframework.core.Ordered",
         "@org.aspectj.lang.annotation.Aspect\nclass PolicyAspect"],
    )  # fmt: skip
    def test_aspect_forms_that_link(self, tmp_path, header):
        aspect = _aspect(f'@Before("@annotation({FQN})")', header=header)
        assert _links(tmp_path, _with_aspect(aspect))

    def test_one_link_per_handler_and_several_aspects_each_link(self, tmp_path):
        files = dict(BASE_FILES)
        # The class and the method both carry the annotation: one link per handler.
        files["pay/TransferService.java"] = TRANSFER_SERVICE.replace(
            "public class TransferService", '@PolicyCheck("C")\npublic class TransferService'
        )
        files["aspect/AuditAspect.java"] = _aspect(f'@Before("@annotation({FQN})")').replace(
            "PolicyAspect", "AuditAspect"
        )
        kb, analyzer = _analyze(tmp_path, files)
        transfer = _cid(kb, "TransferService.transfer")
        handlers = [handler for handler, _ in analyzer.annotation_handlers[transfer]]
        assert handlers == sorted(
            _cid(kb, s)
            for s in ("AuditAspect.advise", "PolicyAspect.apply", "PolicyAspect.applyToType")
        )

    def test_links_are_deterministic_across_component_order(self, tmp_path):
        _, forward = _analyze(tmp_path / "a", BASE_FILES)
        _, backward = _analyze(tmp_path / "b", BASE_FILES, reverse=True)
        assert _annotation_links(forward) == _annotation_links(backward)


# ── the Spring adapter: refusals ─────────────────────────────────────────


class TestRefusedShapes:
    @pytest.mark.parametrize(
        "advice,params",
        [
            (f'@Before("!@annotation({FQN})")', ""),
            (f'@Before("@annotation({FQN}) && execution(* *(..))")', ""),
            (f'@Before("execution(* *(..)) and @annotation({FQN})")', ""),
            (f'@Before("({FQN})")', ""),
            (f'@Before("@annotation(PolicyCheck) || @annotation({FQN})")', ""),  # a simple type name
            (f'@Before("@annotation({FQN}) || within(com.example..*)")', ""),
            (f'@Before("@annotation(com.example.pay.TransferService) || @annotation({FQN})")', ""),
            ('@Before("Other.checked()")', ""),
            ('@Before("undefined()")', ""),
            ('@Before("\\u0040annotation(com.example.annot.PolicyCheck)")', ""),
            ('@Before("@annotation(com.example.annot.PolicyCheck)\\t")', ""),
            (f'@Before("""\n        @annotation({FQN})""")', ""),
            ("@Before(PC)", ""),
            ('@Before(PC + "")', ""),
            (f'@AfterReturning(value = "@annotation({FQN})", pointcut = "@annotation({FQN})")', ""),
            # Advice parameters the pointcut does not bind, or binds otherwise.
            (f'@Before("@annotation({FQN})")', "String s"),
            ('@Before("@annotation(check)")', "ProceedingJoinPoint pjp, PolicyCheck check"),
            ('@Before("@annotation(check)")', "PolicyCheck check, PolicyCheck other"),
            (f'@Before("@annotation(check) || @annotation({FQN})")', "PolicyCheck check"),
            ('@Before("@within(check)")', "PolicyCheck check"),
            ('@Before("@annotation(check)")', "String check"),
            ('@AfterReturning(pointcut = "@annotation(check)", returning = "r")', "PolicyCheck check"),
            ('@Before(value = "@annotation(check)", argNames = "a, b")', "PolicyCheck check"),
            # A returning type narrower than Object: Spring skips other return values.
            (f'@AfterReturning(pointcut = "@annotation({FQN})", returning = "r")', "String r"),
            (f'@AfterReturning(pointcut = "@annotation({FQN})", returning = "r")', "int r"),
            # Several AspectJ annotations on one method.
            (f'@Before("@annotation({FQN})") @After("@annotation({FQN})")', ""),
            # Named pointcuts: one with parameters, a cycle.
            ('@Before("withParam()")', ""),
            ('@Before("loop()")', ""),
        ],
    )  # fmt: skip
    def test_expression_or_binding_refused(self, tmp_path, advice, params):
        members = (
            '    static final String PC = "@annotation(com.example.annot.PolicyCheck)";\n'
            '    @Pointcut("@annotation(check)")\n    void withParam(PolicyCheck check) {\n    }\n'
            '    @Pointcut("loop()")\n    void loop() {\n    }\n'
        )
        if "withParam" not in advice and "loop" not in advice:
            members = members.split("    @Pointcut")[0]
        assert not _links(tmp_path, _with_aspect(_aspect(advice, params, members=members)))

    @pytest.mark.parametrize(
        "extra,expected",
        [
            ({}, True),
            ({"aspect/Object.java": "package com.example.aspect;\n\npublic class Object {\n}\n"},
             False),
        ],
        ids=["java_lang_object", "same_package_object"],
    )  # fmt: skip
    def test_returning_object_must_be_java_lang_object(self, tmp_path, extra, expected):
        advice = f'@AfterReturning(pointcut = "@annotation({FQN})", returning = "r")'
        assert _links(tmp_path, _with_aspect(_aspect(advice, "Object r"), **extra)) is expected

    @pytest.mark.parametrize(
        "sibling", ["execution(* com.example..*(..))", "@annotation(PolicyCheck)"]
    )
    def test_a_refused_sibling_pointcut_refuses_every_named_reference(self, tmp_path, sibling):
        sibling = f'    @Pointcut("{sibling}")\n    void services() {{\n    }}\n'
        checked = f'    @Pointcut("@annotation({FQN})")\n    void checked() {{\n    }}\n'
        refused = _aspect('@Before("checked()")', members=checked + sibling)
        assert not _links(tmp_path / "refused", _with_aspect(refused))
        # An advice that references no named pointcut is unaffected.
        direct = _aspect(f'@Before("@annotation({FQN})")', members=checked + sibling)
        assert _links(tmp_path / "direct", _with_aspect(direct))

    @pytest.mark.parametrize(
        "header,extra",
        [
            ('@Aspect("perthis(this(com.example.pay.TransferService))")\npublic class PolicyAspect', {}),
            ("@Aspect\npublic abstract class PolicyAspect", {}),
            ("@Aspect\npublic class PolicyAspect extends com.acme.AuditSupport", {}),
            ("@Aspect\n@org.aspectj.lang.annotation.DeclarePrecedence(\"*\")\npublic class PolicyAspect", {}),
            ("@Aspect #\npublic class PolicyAspect", {}),
            ("@Aspect\npublic class PolicyAspect",
             {"aspect/SubAspect.java": "package com.example.aspect;\n\n"
              "public class SubAspect extends PolicyAspect {\n}\n"}),
            ("@Aspect\npublic interface PolicyAspect", {}),
            ("@com.example.aspect.Aspect\npublic class PolicyAspect",
             {"aspect/Aspect.java": "package com.example.aspect;\n\npublic @interface Aspect {\n}\n"}),
            # The repository declares the framework's name itself.
            ("@Aspect\npublic class PolicyAspect",
             {"lib/Before.java": "package org.aspectj.lang.annotation;\n\npublic @interface Before {\n"
              "    String value();\n}\n"}),
        ],
        ids=["per_clause", "abstract", "supertype", "declare_precedence", "header_error",
             "extended", "interface", "not_aspectj", "framework_name_declared"],
    )  # fmt: skip
    def test_aspect_refused(self, tmp_path, header, extra):
        aspect = _aspect(f'@Before("@annotation({FQN})")', header=header)
        assert not _links(tmp_path, _with_aspect(aspect, **extra))

    def test_advice_header_that_does_not_parse_is_refused(self, tmp_path):
        aspect = _aspect(f'@Before("@annotation({FQN})")').replace(
            "public void advise() {", "public void advise() throws {"
        )
        assert not _links(tmp_path, _with_aspect(aspect))


# ── the Spring adapter: methods left out on the annotated side ───────────


class TestTargetSide:
    @pytest.mark.parametrize(
        "old,new,extra",
        [
            ("public String transfer", "private String transfer", {}),
            ("public String transfer", "public static String transfer", {}),
            ("public String transfer", "public final String transfer", {}),
            ("public class TransferService", "public final class TransferService", {}),
            ("public class TransferService", "@org.aspectj.lang.annotation.Aspect\npublic class TransferService", {}),
            ("public class TransferService", "public class TransferService implements org.aopalliance.intercept.MethodInterceptor", {}),
            ("public class TransferService", "public class TransferService implements BeanPostProcessor", {}),
            ("public class TransferService", "public class TransferService extends BaseAdvisor",
             {"pay/BaseAdvisor.java": "package com.example.pay;\n\npublic abstract class BaseAdvisor "
              "extends org.springframework.aop.support.AbstractPointcutAdvisor {\n}\n"}),
            ("public class TransferService", "public class TransferService extends OtherAspect",
             {"pay/OtherAspect.java": "package com.example.pay;\n\n@org.aspectj.lang.annotation.Aspect\n"
              "public class OtherAspect {\n}\n"}),
            ("public class TransferService", "@AuditAspect\npublic class TransferService",
             {"pay/AuditAspect.java": "package com.example.pay;\n\n@org.aspectj.lang.annotation.Aspect\n"
              "public @interface AuditAspect {\n}\n"}),
            ("public String transfer(String req) {", "public String transfer(String req) throws {", {}),
        ],
        ids=["private", "static", "final_method", "final_class", "aspect_class", "interceptor",
             "post_processor", "infrastructure_base", "aspect_subclass", "aspect_stereotype",
             "header_error"],
    )  # fmt: skip
    def test_method_left_out_gets_no_link(self, tmp_path, old, new, extra):
        service = TRANSFER_SERVICE.replace(old, new).replace(
            "import com.example.annot.PolicyCheck;",
            "import com.example.annot.PolicyCheck;\nimport com.example.aspect.PolicyAspect;",
        )
        assert new in service
        files = {**BASE_FILES, **extra, "pay/TransferService.java": service}
        assert not _links(tmp_path, files)

    @pytest.mark.parametrize(
        "source",
        [
            "package com.example.pay;\n\nimport com.example.annot.PolicyCheck;\n\npublic enum Kind {\n"
            "    A;\n\n    @PolicyCheck\n    public String transfer(String r) {\n        return r;\n    }\n}\n",
            "package com.example.pay;\n\nimport com.example.annot.PolicyCheck;\n\npublic interface Api {\n"
            "    @PolicyCheck\n    default String transfer(String r) {\n        return r;\n    }\n}\n",
            "package com.example.pay;\n\nimport com.example.annot.PolicyCheck;\n\npublic abstract class "
            "Base {\n    @PolicyCheck\n    public abstract String transfer(String r);\n}\n",
        ],
        ids=["enum", "interface", "abstract_method"],
    )
    def test_enums_interfaces_and_abstract_methods_get_no_link(self, tmp_path, source):
        files = {**BASE_FILES, "pay/Other.java": source}
        kb, analyzer = _analyze(tmp_path, files)
        other = {c.id for c in kb.components if Path(c.file_path).name == "Other.java"}
        assert any(derive_display_name(c, "java").endswith(".transfer") for c in other)
        assert not other & set(_annotation_links(analyzer))
        assert _links(tmp_path / "control", BASE_FILES)

    def test_object_methods_a_proxy_never_advises_get_no_link(self, tmp_path):
        members = (
            "    @Override\n    public boolean equals(Object o) {\n        return this == o;\n    }\n\n"
            "    @Override\n    public int hashCode() {\n        return 1;\n    }\n\n"
            "    @Override\n    protected void finalize() {\n    }\n\n"
            '    @Override\n    public String toString() {\n        return "L";\n    }\n\n'
            "    public int hashCode(int seed) {\n        return seed;\n    }\n\n"
            "    public boolean equals(Object a, Object b) {\n        return a == b;\n    }\n\n"
        )
        ledger = LEDGER_SERVICE.replace(
            "    private String hidden", members + "    private String hidden"
        )
        kb, analyzer = _analyze(
            tmp_path / "within", {**BASE_FILES, "pay/LedgerService.java": ledger}
        )
        linked = sorted(
            derive_display_name(c, "java")
            for c in _annotation_links(analyzer)
            if "LedgerService" in c
        )
        # equals(Object), hashCode() and finalize() are left out; toString and
        # the overloads with other parameter counts are advised as usual.
        assert linked == [
            "LedgerService.equals", "LedgerService.hashCode", "LedgerService.settle",
            "LedgerService.toString",
        ]  # fmt: skip
        assert len(_annotation_links(analyzer)) == 5  # transfer + the four above

        for name in ("equals(Object o)", "hashCode()", "finalize()"):
            service = TRANSFER_SERVICE.replace(
                "public String transfer(String req)", f"public int {name}"
            )
            assert name in service
            assert not _links(tmp_path / name[:4], {**BASE_FILES, "pay/TransferService.java": service},
                              suffix=f"TransferService.{name.split('(')[0]}")  # fmt: skip
        tostring = TRANSFER_SERVICE.replace(
            "public String transfer(String req)", "public String toString()"
        )
        assert _links(tmp_path / "tostring", {**BASE_FILES, "pay/TransferService.java": tostring},
                      suffix="TransferService.toString")  # fmt: skip

    def test_two_methods_starting_on_one_line_are_refused(self, tmp_path):
        one_line = (
            "package com.example.pay;\n\nimport com.example.annot.PolicyCheck;\n\n"
            "public class OneLine {\n    @PolicyCheck public String a(String x) { return x; } "
            "public String zz(String x) { return x; }\n\n"
            "    @PolicyCheck\n    public String b(String x) {\n        return x;\n    }\n}\n"
        )
        kb, analyzer = _analyze(
            tmp_path / "annotated", {**BASE_FILES, "pay/OneLine.java": one_line}
        )
        linked = {derive_display_name(c, "java") for c in _annotation_links(analyzer)}
        assert linked == {"OneLine.b", "TransferService.transfer", "LedgerService.settle"}

        aspect = POLICY_ASPECT.replace(
            '    @Before("@within(com.example.annot.PolicyCheck)")\n    public void applyToType() {\n    }\n',
            '    @Before("@within(com.example.annot.PolicyCheck)") public void applyToType() { } '
            "public void spare() { }\n",
        )
        assert "{ } public void spare()" in aspect
        kb, analyzer = _analyze(tmp_path / "advice", _with_aspect(aspect))
        assert {
            derive_display_name(caller, "java"): [derive_display_name(h, "java") for h in hs]
            for caller, hs in _annotation_links(analyzer).items()
        } == {"TransferService.transfer": ["PolicyAspect.apply"]}  # applyToType's line is ambiguous


# ── the Spring adapter: names ────────────────────────────────────────────


def _usage(imports: str, annotation: str = "@PolicyCheck", package: str = "com.example.pay") -> str:
    return (
        f"package {package};\n\n{imports}\n\npublic class TransferService {{\n"
        f"    {annotation}\n    public String transfer(String req) {{\n        return req;\n    }}\n}}\n"
    )


class TestNameResolution:
    @pytest.mark.parametrize(
        "service,extra,expected",
        [
            (_usage("import com.example.annot.PolicyCheck;"), {}, True),
            (_usage("", f"@{FQN}"), {}, True),
            (_usage("import com.example.annot.*;"), {}, True),
            (_usage("", package="com.example.annot"), {}, True),
            # An explicit import of a library annotation binds the name elsewhere.
            (_usage("import org.lib.PolicyCheck;"), {}, False),
            # Nothing visibly imports the name.
            (_usage("import org.lib.*;"), {}, False),
            # A static import or another nested type of that name may shadow it.
            (_usage("import com.example.annot.PolicyCheck;\nimport static org.lib.Holder.PolicyCheck;"), {}, False),
            (_usage("import com.example.annot.PolicyCheck;"),
             {"pay/Holder.java": "package com.example.pay;\n\npublic class Holder {\n"
              "    public @interface PolicyCheck {\n    }\n}\n"}, False),
        ],
        ids=["import", "qualified", "on_demand", "same_package", "library_import", "unresolved", "static_import", "nested_type"],
    )  # fmt: skip
    def test_usage_name(self, tmp_path, service, extra, expected):
        files = {**BASE_FILES, **extra, "pay/TransferService.java": service}
        assert _links(tmp_path, files) is expected

    def test_name_two_on_demand_imports_provide_is_ambiguous(self, tmp_path):
        other = "com.example.other.PolicyCheck"
        aspect = _aspect(f'@Before("@annotation({FQN}) || @annotation({other})")')
        service = _usage("import com.example.annot.*;\nimport com.example.other.*;")
        files = _with_aspect(aspect, **{
            "other/PolicyCheck.java": POLICY_CHECK.replace("annot;", "other;"),
            "pay/TransferService.java": service,
        })  # fmt: skip
        assert not _links(tmp_path, files)

    def test_library_annotation_of_the_same_simple_name_is_not_linked(self, tmp_path):
        """The Hibernate ``@Audited`` trap: an imported library annotation
        never matches an in-repo annotation of the same simple name."""
        audited = POLICY_CHECK.replace("PolicyCheck", "Audited").replace("annot;", "pay;")
        aspect = _aspect('@Before("@annotation(com.example.pay.Audited)")')
        service = _usage("import org.hibernate.envers.Audited;", "@Audited")
        files = _with_aspect(
            aspect, **{"pay/Audited.java": audited, "pay/TransferService.java": service}
        )
        assert not _links(tmp_path / "library", files)
        files["pay/TransferService.java"] = _usage("", "@Audited")  # same package: linked
        assert _links(tmp_path / "same_package", files)

    def test_imported_nested_annotation_links(self, tmp_path):
        holder = (
            "package com.example.annot;\n\npublic class Holder {\n"
            + "\n".join("    " + line for line in POLICY_CHECK.split("\n")[5:9])
            .replace("PolicyCheck", "Marker")
            .replace(
                "@Retention(RetentionPolicy.RUNTIME)",
                "@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)",
            )
            + "\n}\n"
        )
        aspect = _aspect('@Before("@annotation(com.example.annot.Holder.Marker)")')
        service = _usage("import com.example.annot.Holder.Marker;", "@Marker")
        files = _with_aspect(
            aspect, **{"annot/Holder.java": holder, "pay/TransferService.java": service}
        )
        assert _links(tmp_path, files)

    @pytest.mark.parametrize(
        "imports,retention,expected",
        [
            ("import java.lang.annotation.*;", "@Retention(RetentionPolicy.RUNTIME)", True),
            ("", "@java.lang.annotation.Retention(java.lang.annotation.RetentionPolicy.RUNTIME)", True),
            ("import java.lang.annotation.Retention;\nimport static java.lang.annotation.RetentionPolicy.RUNTIME;",
             "@Retention(RUNTIME)", True),
            ("import java.lang.annotation.*;", "@Retention(value = RetentionPolicy.RUNTIME)", True),
            ("import java.lang.annotation.*;", "@Retention(RetentionPolicy.CLASS)", False),
            ("import java.lang.annotation.*;", "", False),
            ("import java.lang.annotation.Retention;", "@Retention(RUNTIME)", False),
            ("import org.lib.Retention;\nimport java.lang.annotation.RetentionPolicy;",
             "@Retention(RetentionPolicy.RUNTIME)", False),
        ],
    )  # fmt: skip
    def test_only_runtime_retention_links(self, tmp_path, imports, retention, expected):
        annotation = f"package com.example.annot;\n\n{imports}\n\n{retention}\npublic @interface PolicyCheck {{\n}}\n"
        files = {**BASE_FILES, "annot/PolicyCheck.java": annotation}
        assert _links(tmp_path, files) is expected


# ── the Spring adapter end to end ────────────────────────────────────────


def _refresh_orchestrator(prior_kb: KnowledgeBase) -> RefreshOrchestrator:
    orch = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_commit_hash": "old"},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )
    orch.kb_manager.import_knowledge_base.return_value = prior_kb
    return orch


def _write_trees(old_root: Path, old_files: dict, clone: Path, new_files: dict) -> None:
    for root, sources in ((old_root, old_files), (clone, new_files)):
        for rel, body in sources.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(body)


def _indexed(root: Path) -> Tuple[KnowledgeBase, FlowAnalyzer]:
    kb = CodeAnalyzer(ComponentCatalog(None)).analyze_directory(root, "space")
    backfill_component_hashes(root, kb.components)
    catalog = ComponentCatalog(None)
    for comp in kb.components:
        catalog.add_component(comp)
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(kb.components)
    return kb, flow


class TestEndToEnd:
    def test_tools_show_the_advice(self, tmp_path):
        kb, analyzer = _analyze(tmp_path, BASE_FILES)
        transfer, advice = _cid(kb, "TransferService.transfer"), _cid(kb, "PolicyAspect.apply")
        deps = analyzer.analyze_dependencies(transfer)
        assert deps.advised_by == [advice] and advice not in deps.direct_dependencies
        assert analyzer.analyze_dependencies(advice).advises == [transfer]
        assert "Advised by (implicit annotation handlers" in _format_dependencies(deps.to_dict())
        flow = analyzer.trace_execution_flow(transfer, 5).to_dict()
        assert f"--(advised by, implicit)--> {advice}" in _format_flow(flow)

    def test_refresh_adding_a_class_annotation_links_and_resummarizes_nothing_extra(self, tmp_path):
        old_files = {
            **BASE_FILES,
            "pay/LedgerService.java": LEDGER_SERVICE.replace('@PolicyCheck("P-9")\n', ""),
        }
        old_root, clone = tmp_path / "old", tmp_path / "clone"
        _write_trees(old_root, old_files, clone, BASE_FILES)
        prior_kb, flow = _indexed(old_root)
        prior_kb.call_graph = flow._call_graph
        prior_kb.annotation_handlers = flow.annotation_handlers
        for comp in prior_kb.components:  # persisted KBs hold repo-relative paths
            comp.file_path = Path(comp.file_path).resolve().relative_to(old_root.resolve())
        settle = _cid(prior_kb, "LedgerService.settle")
        assert settle not in prior_kb.annotation_handlers

        orch = _refresh_orchestrator(prior_kb)
        orch._clone_dir = clone
        orch._new_commit_hash = "new"
        orch._file_changes = [FileChange("pay/LedgerService.java", ChangeType.MODIFIED)]
        orch._step_parse_changed()
        orch._step_merge()
        before = orch._refresh_plan.components_to_summarize()
        orch._step_rebuild_call_graph()
        # The new link is computed and persisted ...
        assert prior_kb.annotation_handlers[settle] == [
            (_cid(prior_kb, "PolicyAspect.applyToType"), 5)
        ]
        # ... but changes no summary.
        assert settle not in orch._refresh_plan.components_to_summarize()
        assert orch._refresh_plan.components_to_summarize() == before

    def test_refresh_of_a_space_with_legacy_ids_keeps_its_links(self, tmp_path):
        """A V2 space indexed before ``stem<digest>`` ids holds ``stem_digest`` ids;
        refresh reconciles re-parsed ids to them, and the links follow."""
        old_root, clone = tmp_path / "old", tmp_path / "clone"
        new_files = {
            **BASE_FILES,
            "pay/TransferService.java": TRANSFER_SERVICE.replace(
                "        return req;\n    }\n}", "        return req.trim();\n    }\n}"
            ),
        }
        _write_trees(old_root, BASE_FILES, clone, new_files)
        prior_kb, flow = _indexed(old_root)
        for comp in prior_kb.components:
            comp.id = _legacy_prefix_id(comp.id)
            comp.parent_component = comp.parent_component and _legacy_prefix_id(
                comp.parent_component
            )
            comp.file_path = Path(comp.file_path).resolve().relative_to(old_root.resolve())
            comp.business_behavior = BusinessBehavior(description=f"about {comp.id}")
        prior_kb.call_graph = {
            _legacy_prefix_id(caller): [(_legacy_prefix_id(e[0]), e[1]) for e in calls]
            for caller, calls in flow._call_graph.items()
        }
        prior_kb.annotation_handlers = {
            _legacy_prefix_id(method): [(_legacy_prefix_id(h), line) for h, line in links]
            for method, links in flow.annotation_handlers.items()
        }
        prior_graph, prior_links = dict(prior_kb.call_graph), dict(prior_kb.annotation_handlers)
        assert all("<" not in c.id for c in prior_kb.components)

        orch = _refresh_orchestrator(prior_kb)
        orch._clone_dir = clone
        orch._new_commit_hash = "new"
        orch._file_changes = [FileChange("pay/TransferService.java", ChangeType.MODIFIED)]
        orch._step_parse_changed()
        orch._step_merge()
        orch._step_rebuild_call_graph()

        merged = KnowledgeBase(source_directory=clone, components=orch._merged_components)
        transfer, post = _cid(merged, "TransferService.transfer"), _cid(merged, "post")
        settle, advice = _cid(merged, "LedgerService.settle"), _cid(merged, "PolicyAspect.apply")
        assert {post, transfer} <= {c.id for c in orch._parsed_components}  # re-parsed...
        assert "<" not in transfer + post + settle + advice  # ...and reconciled
        assert prior_kb.annotation_handlers == prior_links
        assert prior_kb.annotation_handlers[transfer] == [(advice, 6)]
        assert {k: v for k, v in prior_kb.call_graph.items() if v} == {
            k: v for k, v in prior_graph.items() if v
        }
        to_summarize = orch._refresh_plan.components_to_summarize()
        assert post in to_summarize and transfer in to_summarize  # callee changed
        assert settle not in to_summarize and advice not in to_summarize


# ── the Spring adapter: build modules ────────────────────────────────────


def _pom(artifact: str, deps=(), *, parent: str = "parent", modules=(), managed=(),
         profile_deps=()) -> str:  # fmt: skip
    """A minimal POM; ``managed`` go into dependencyManagement, which is no dependency."""

    def dependencies(names):
        return "".join(
            f"<dependency><groupId>com.example</groupId><artifactId>{n}</artifactId></dependency>"
            for n in names
        )

    parent_xml = (
        f"<parent><groupId>com.example</groupId><artifactId>{parent}</artifactId></parent>"
        if parent else ""
    )  # fmt: skip
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
        f"  {parent_xml}<artifactId>{artifact}</artifactId>\n"
        + (f"  <modules>{''.join(f'<module>{m}</module>' for m in modules)}</modules>\n" if modules else "")
        + (f"  <dependencyManagement><dependencies>{dependencies(managed)}</dependencies>"
           "</dependencyManagement>\n" if managed else "")
        + (f"  <dependencies>{dependencies(deps)}</dependencies>\n" if deps else "")
        + (f"  <profiles><profile><id>p</id><dependencies>{dependencies(profile_deps)}"
           "</dependencies></profile></profiles>\n" if profile_deps else "")
        + "</project>\n"
    )  # fmt: skip


def _java(module: str, package: str, name: str, body: str) -> Tuple[str, str]:
    path = f"{module}/src/main/java/{package.replace('.', '/')}/{name}.java"
    return path, f"package {package};\n\n{body}"


def _app_aspect(package: str) -> str:
    return POLICY_ASPECT.replace("package com.example.aspect;", f"package {package};")


def _controller(package: str, name: str) -> str:
    return (
        f"package {package};\n\nimport com.example.annot.PolicyCheck;\n\npublic class {name} {{\n"
        "    @PolicyCheck\n    public String handle(String r) {\n        return r;\n    }\n}\n"
    )


def _modular(tmp_path: Path, files: Dict[str, str]) -> Set[Tuple[str, str]]:
    """(annotated method, advice) pairs as "module/Class.method" strings."""
    kb, analyzer = _analyze(tmp_path, files)
    module_of = {c.id: Path(c.file_path).relative_to(tmp_path).parts[0] for c in kb.components}
    return {
        (f"{module_of[caller]}/{derive_display_name(caller, 'java')}",
         f"{module_of[h]}/{derive_display_name(h, 'java')}")
        for caller, handlers in _annotation_links(analyzer).items()
        for h in handlers
    }  # fmt: skip


def _two_apps(*, mgr_pom: Optional[str] = None, mch_pom: Optional[str] = None) -> Dict[str, str]:
    """The jeepay shape: core (annotation), service, and two applications that
    each carry their own aspect for the same annotation."""
    files = {
        "pom.xml": _pom("parent", parent="", modules=["core", "service", "mgr", "mch"],
                        managed=["core", "service", "mgr", "mch"]),
        "core/pom.xml": _pom("core"),
        "service/pom.xml": _pom("service", ["core"]),
        "mgr/pom.xml": mgr_pom if mgr_pom is not None else _pom("mgr", ["service"]),
        "mch/pom.xml": mch_pom if mch_pom is not None else _pom("mch", ["service"]),
    }  # fmt: skip
    for module, package, name, body in (
        ("core", "com.example.annot", "PolicyCheck", POLICY_CHECK.split("\n", 2)[2]),
        ("mgr", "com.example.mgr", "PolicyAspect", _app_aspect("com.example.mgr").split("\n", 2)[2]),
        ("mch", "com.example.mch", "PolicyAspect", _app_aspect("com.example.mch").split("\n", 2)[2]),
        ("mgr", "com.example.mgr", "MgrController", _controller("com.example.mgr", "MgrController").split("\n", 2)[2]),
        ("mch", "com.example.mch", "MchController", _controller("com.example.mch", "MchController").split("\n", 2)[2]),
    ):  # fmt: skip
        path, text = _java(module, package, name, body)
        files[path] = text
    return files


OWN_APP_ONLY = {
    ("mgr/MgrController.handle", "mgr/PolicyAspect.apply"),
    ("mch/MchController.handle", "mch/PolicyAspect.apply"),
}
EVERY_PAIR = OWN_APP_ONLY | {
    ("mgr/MgrController.handle", "mch/PolicyAspect.apply"),
    ("mch/MchController.handle", "mgr/PolicyAspect.apply"),
}


class TestBuildModules:
    def test_an_application_aspect_does_not_link_methods_of_another_application(self, tmp_path):
        assert _modular(tmp_path, _two_apps()) == OWN_APP_ONLY

    def test_a_shared_core_aspect_links_the_methods_of_every_application(self, tmp_path):
        files = _two_apps()
        for path in [p for p in files if p.endswith("PolicyAspect.java")]:
            del files[path]
        path, text = _java(
            "core", "com.example.aspect", "PolicyAspect", POLICY_ASPECT.split("\n", 2)[2]
        )
        files[path] = text
        assert _modular(tmp_path, files) == {
            ("mgr/MgrController.handle", "core/PolicyAspect.apply"),
            ("mch/MchController.handle", "core/PolicyAspect.apply"),
        }

    def test_a_core_bean_is_linked_to_the_aspect_of_an_application_depending_on_it(self, tmp_path):
        files = _two_apps()
        path, text = _java("service", "com.example.svc", "Ledger",
                           _controller("com.example.svc", "Ledger").split("\n", 2)[2])  # fmt: skip
        files[path] = text
        assert _modular(tmp_path, files) == OWN_APP_ONLY | {
            ("service/Ledger.handle", "mgr/PolicyAspect.apply"),
            ("service/Ledger.handle", "mch/PolicyAspect.apply"),
        }

    def test_dependencies_inherited_from_the_parent_or_in_a_profile_count(self, tmp_path):
        files = _two_apps(mgr_pom=_pom("mgr", profile_deps=["mch"]))
        assert _modular(tmp_path / "profile", files) == EVERY_PAIR  # mgr's classpath holds mch
        files = _two_apps()
        files["pom.xml"] = _pom(
            "parent", ["mch"], parent="", modules=["core", "service", "mgr", "mch"]
        )
        assert _modular(tmp_path / "inherited", files) == EVERY_PAIR

    def test_a_single_module_repository_is_not_restricted(self, tmp_path):
        files = {"pom.xml": _pom("app", parent="")}
        for path, text in _two_apps().items():
            if path.endswith(".java"):
                files["src/" + path.split("/src/", 1)[1]] = text
        kb, analyzer = _analyze(tmp_path, files)
        pairs = {
            (derive_display_name(caller, "java"), Path(file_of).parent.name)
            for caller, hs in _annotation_links(analyzer).items()
            for file_of in (str(next(c.file_path for c in kb.components if c.id == h)) for h in hs)
        }
        assert pairs == {(c, app) for c in ("MgrController.handle", "MchController.handle")
                         for app in ("mgr", "mch")}  # fmt: skip

    @pytest.mark.parametrize(
        "mch_pom",
        ["<project><artifactId>mch", "not xml at all",
         '<?xml version="1.0"?>\n<!DOCTYPE project [<!ENTITY dep "service">]>\n'
         "<project><artifactId>mch</artifactId><dependencies><dependency><artifactId>&dep;"
         "</artifactId></dependency></dependencies></project>\n",
         "<project><dependencies/></project>"],
        ids=["truncated", "not_xml", "entity", "no_artifact_id"],
    )  # fmt: skip
    def test_an_unreadable_build_file_lifts_the_restriction(self, tmp_path, mch_pom):
        assert _modular(tmp_path, _two_apps(mch_pom=mch_pom)) == EVERY_PAIR

    def test_no_build_files_or_no_in_repo_dependencies_lift_the_restriction(self, tmp_path):
        files = {p: t for p, t in _two_apps().items() if not p.endswith("pom.xml")}
        assert _modular(tmp_path / "none", files) == EVERY_PAIR
        files = _two_apps(mgr_pom=_pom("mgr"), mch_pom=_pom("mch"))
        files["service/pom.xml"] = _pom("service")
        assert _modular(tmp_path / "independent", files) == EVERY_PAIR

    def test_gradle_project_dependencies(self, tmp_path):
        files = {p: t for p, t in _two_apps().items() if not p.endswith("pom.xml")}
        files["settings.gradle"] = (
            "rootProject.name = 'demo'\ninclude 'core', 'service', 'mgr', 'mch'\n"
        )
        files["core/build.gradle"] = "plugins { id 'java-library' }\n"
        files["service/build.gradle"] = "dependencies {\n    api project(':core')\n}\n"
        files["mgr/build.gradle"] = (
            "dependencies {\n    implementation project(path: ':service')\n}\n"
        )
        files["mch/build.gradle.kts"] = (
            'dependencies {\n    implementation(project(":service"))\n}\n'
        )
        assert _modular(tmp_path / "gradle", files) == OWN_APP_ONLY
        files["mch/build.gradle.kts"] = "dependencies {\n    implementation(projects.service)\n}\n"
        assert _modular(tmp_path / "accessor", files) == EVERY_PAIR
        files["mch/build.gradle.kts"] = (
            'dependencies {\n    implementation(project(":nowhere"))\n}\n'
        )
        assert _modular(tmp_path / "unresolved", files) == EVERY_PAIR

    def test_gradle_subprojects_blocks_below_the_root_apply_to_their_projects(self, tmp_path):
        files = {p: t for p, t in _two_apps().items() if not p.endswith("pom.xml")}
        files = {
            ("apps/" + p if p.startswith(("mgr/", "mch/")) else p): t for p, t in files.items()
        }
        for path in [p for p in files if p.endswith("PolicyAspect.java")]:
            del files[path]
        path, text = _java(
            "core", "com.example.aspect", "PolicyAspect", POLICY_ASPECT.split("\n", 2)[2]
        )
        files[path] = text
        files["settings.gradle"] = "include ':core', ':apps:mgr', ':apps:mch'\n"
        files["core/build.gradle"] = "plugins { id 'java-library' }\n"
        files["apps/build.gradle"] = (
            "subprojects {\n    dependencies { implementation project(':core') }\n}\n"
        )
        files["apps/mgr/build.gradle"] = "plugins { id 'java' }\n"
        files["apps/mch/build.gradle"] = "plugins { id 'java' }\n"
        assert _modular(tmp_path, files) == {
            ("apps/MgrController.handle", "core/PolicyAspect.apply"),
            ("apps/MchController.handle", "core/PolicyAspect.apply"),
        }

    def test_a_module_in_a_directory_named_like_build_output_is_seen(self, tmp_path):
        # "out" (like "bin" and "target") is analysed but skipped by the module walk.
        files = {(p.replace("mch/", "out/", 1) if p.startswith("mch/") else p): t
                 for p, t in _two_apps().items()}  # fmt: skip
        files["out/pom.xml"] = _pom("out", ["service"])
        assert _modular(tmp_path, files) == {
            ("mgr/MgrController.handle", "mgr/PolicyAspect.apply"),
            ("out/MchController.handle", "out/PolicyAspect.apply"),
        }

    @pytest.mark.parametrize("skipped", ["out", "target"])
    def test_a_file_under_a_skipped_directory_without_a_build_file_is_not_restricted(
        self, tmp_path, skipped
    ):
        files = _two_apps()
        files[f"mgr/{skipped}/generated/com/example/gen/Generated.java"] = _controller(
            "com.example.gen", "Generated"
        )
        assert _modular(tmp_path, files) == OWN_APP_ONLY | {
            ("mgr/Generated.handle", "mgr/PolicyAspect.apply"),
            ("mgr/Generated.handle", "mch/PolicyAspect.apply"),
        }

    def test_a_java_package_named_like_an_output_directory_stays_scoped(self, tmp_path):
        files = _two_apps()
        path, text = _java("mgr", "com.example.mgr.target", "TargetController",
                           _controller("com.example.mgr.target", "TargetController").split("\n", 2)[2])  # fmt: skip
        files[path] = text
        assert "/com/example/mgr/target/" in path
        assert _modular(tmp_path, files) == OWN_APP_ONLY | {
            ("mgr/TargetController.handle", "mgr/PolicyAspect.apply"),
        }

    def test_build_files_above_the_sources_lift_the_restriction(self, tmp_path):
        (tmp_path / "pom.xml").write_text(_pom("outside", parent=""), encoding="utf-8")
        (tmp_path / "sibling").mkdir()
        (tmp_path / "sibling" / "pom.xml").write_text(_pom("mgr", ["mch"]), encoding="utf-8")
        assert _modular(tmp_path / "repo", _two_apps()) == EVERY_PAIR

    def test_test_scoped_dependencies_do_not_join_applications(self, tmp_path):
        mgr_pom = _pom("mgr", ["service"]).replace(
            "</dependencies>",
            "<dependency><groupId>com.example</groupId><artifactId>mch</artifactId>"
            "<scope>test</scope></dependency></dependencies>",
        )
        assert _modular(tmp_path / "maven", _two_apps(mgr_pom=mgr_pom)) == OWN_APP_ONLY
        files = {p: t for p, t in _two_apps().items() if not p.endswith("pom.xml")}
        files["settings.gradle"] = "include 'core', 'service', 'mgr', 'mch'\n"
        files["core/build.gradle"] = "plugins { id 'java-library' }\n"
        files["service/build.gradle"] = "dependencies {\n    api project(':core')\n}\n"
        files["mgr/build.gradle"] = (
            "dependencies {\n    implementation project(':service')\n"
            "    testImplementation project(':mch')\n    testRuntimeOnly(project(':mch'))\n}\n"
        )
        files["mch/build.gradle.kts"] = (
            'dependencies {\n    implementation(project(":service"))\n}\n'
        )
        assert _modular(tmp_path / "gradle", files) == OWN_APP_ONLY
        files["mgr/build.gradle"] += "dependencies {\n    runtimeOnly project(':mch')\n}\n"
        assert _modular(tmp_path / "runtime", files) == EVERY_PAIR

    def test_a_dependency_with_another_group_id_is_not_the_in_repo_module(self, tmp_path):
        def mgr_pom(group: str) -> str:
            return _pom("mgr", ["service"]).replace(
                "</dependencies>",
                f"<dependency><groupId>{group}</groupId><artifactId>mch</artifactId></dependency>"
                "</dependencies>",
            )

        files = _two_apps(mgr_pom=mgr_pom("org.other"))
        assert _modular(tmp_path / "external", files) == OWN_APP_ONLY
        files = _two_apps(mgr_pom=mgr_pom("${project.groupId}"))
        assert _modular(tmp_path / "property", files) == EVERY_PAIR  # unknown group: matches

    def test_a_multi_module_repository_using_project_group_id_stays_scoped(self, tmp_path):
        def pom(artifact: str, deps=()) -> str:
            return _pom(artifact, deps).replace(
                "<groupId>com.example</groupId><artifactId>", "<groupId>${project.groupId}</groupId><artifactId>"
            ).replace(
                "<parent><groupId>${project.groupId}</groupId>", "<parent><groupId>com.example</groupId>"
            )  # fmt: skip

        files = _two_apps(mgr_pom=pom("mgr", ["service"]), mch_pom=pom("mch", ["service"]))
        files["service/pom.xml"] = pom("service", ["core"])
        assert "${project.groupId}</groupId><artifactId>service" in files["mgr/pom.xml"]
        assert _modular(tmp_path, files) == OWN_APP_ONLY

    @pytest.mark.parametrize(
        "group,artifact,lifted",
        [("org.scala-lang", "scala-library_${scala.binary.version}", False),
         ("com.example", "${service.artifact}", True),
         ("${project.groupId}", "${service.artifact}", True),
         (None, "${service.artifact}", True)],
        ids=["external", "in_repo_group", "property_group", "no_group"],
    )  # fmt: skip
    def test_a_property_artifact_id_lifts_the_restriction_unless_external(
        self, tmp_path, group, artifact, lifted
    ):
        group_xml = f"<groupId>{group}</groupId>" if group else ""
        mgr_pom = _pom("mgr", ["service"]).replace(
            "</dependencies>",
            f"<dependency>{group_xml}<artifactId>{artifact}</artifactId></dependency></dependencies>",
        )
        expected = EVERY_PAIR if lifted else OWN_APP_ONLY
        assert _modular(tmp_path, _two_apps(mgr_pom=mgr_pom)) == expected

    def test_a_property_artifact_id_lifts_when_in_repo_group_ids_are_properties(self, tmp_path):
        def own_group(pom: str) -> str:
            return pom.replace(
                "</parent><artifactId>", "</parent><groupId>${g}</groupId><artifactId>"
            )

        mgr_pom = _pom("mgr", ["service"]).replace(
            "</dependencies>",
            "<dependency><groupId>com.example</groupId><artifactId>${service.artifact}</artifactId>"
            "</dependency></dependencies>",
        )
        files = _two_apps(mgr_pom=own_group(mgr_pom), mch_pom=own_group(_pom("mch", ["service"])))
        files["core/pom.xml"] = own_group(files["core/pom.xml"])
        files["service/pom.xml"] = own_group(files["service/pom.xml"])
        assert "<groupId>${g}</groupId><artifactId>service" in files["service/pom.xml"]
        # com.example may well be one of the modules' groupIds: not taken as external.
        assert _modular(tmp_path, files) == EVERY_PAIR

    def test_a_property_in_a_module_artifact_id_lifts_the_restriction(self, tmp_path):
        files = _two_apps(mch_pom=_pom("${mch.name}", ["service"]))
        assert _modular(tmp_path, files) == EVERY_PAIR

    @pytest.mark.parametrize(
        "reference",
        ['project(mapOf("path" to ":service"))', "project(serviceProject)"],
        ids=["map_of", "variable"],
    )
    def test_a_non_literal_gradle_project_reference_lifts_the_restriction(
        self, tmp_path, reference
    ):
        files = {p: t for p, t in _two_apps().items() if not p.endswith("pom.xml")}
        files["settings.gradle"] = "include 'core', 'service', 'mgr', 'mch'\n"
        files["core/build.gradle"] = "plugins { id 'java-library' }\n"
        files["service/build.gradle"] = "dependencies {\n    api project(':core')\n}\n"
        files["mgr/build.gradle"] = "dependencies {\n    implementation project(':service')\n}\n"
        files["mch/build.gradle.kts"] = f"dependencies {{\n    implementation({reference})\n}}\n"
        assert _modular(tmp_path, files) == EVERY_PAIR
