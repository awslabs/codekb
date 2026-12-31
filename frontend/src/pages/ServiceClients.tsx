import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Button from "@cloudscape-design/components/button";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import Modal from "@cloudscape-design/components/modal";
import Multiselect, { MultiselectProps } from "@cloudscape-design/components/multiselect";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import Table from "@cloudscape-design/components/table";
import { api, ApiError, CreatedServiceClient, ServiceClient } from "../api/client";
import CodeBlock from "../components/CodeBlock";
import CopyButton from "../components/CopyButton";

// The MCP server entry for a client that can only send fixed headers, such as
// an agent platform's MCP settings. The secret is a ${VAR}
// reference there, never inline.
const mcpServerJson = (mcpUrl: string | null) =>
  JSON.stringify(
    {
      codekb: {
        type: "http",
        url: mcpUrl ?? "https://<codekb-host>/mcp/mcp",
        headers: { Authorization: "Basic ${CODEKB_CLIENT_CREDENTIALS}" },
      },
    },
    null,
    2,
  );

const errorText = (e: unknown, fallback: string) =>
  e instanceof Error && e.message ? e.message : fallback;

export default function ServiceClients() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const caps = useQuery({
    queryKey: ["service-client-capabilities"],
    queryFn: api.getServiceClientCapabilities,
  });
  const allowed = !!caps.data?.enabled && !!caps.data?.is_admin;

  const clients = useQuery({
    queryKey: ["service-clients"],
    queryFn: api.listServiceClients,
    enabled: allowed,
  });
  const hyperspaces = useQuery({
    queryKey: ["hyperspaces"],
    queryFn: api.listHyperspaces,
    enabled: allowed,
  });

  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const [selected, setSelected] = useState<ServiceClient[]>([]);
  const [busy, setBusy] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  // Create / edit share one form: a name (create only) and the hyperspaces.
  const [editing, setEditing] = useState<"create" | ServiceClient | null>(null);
  const [name, setName] = useState("");
  const [chosen, setChosen] = useState<readonly MultiselectProps.Option[]>([]);
  const [created, setCreated] = useState<CreatedServiceClient | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const hyperspaceName = useMemo(() => {
    const byId: Record<string, string> = {};
    for (const h of hyperspaces.data ?? []) byId[h.hyperspace_id] = h.name;
    return (id: string) => byId[id] ?? t("serviceClients.hyperspaceMissing", { id });
  }, [hyperspaces.data, t]);

  const hyperspaceOptions: MultiselectProps.Option[] = (hyperspaces.data ?? []).map((h) => ({
    label: h.name,
    value: h.hyperspace_id,
    description: t("serviceClients.spaceCount", { count: h.space_ids.length }),
  }));

  const notify = (type: FlashbarProps.Type, content: string) =>
    setFlash([
      { type, content, dismissible: true, id: String(Date.now()), onDismiss: () => setFlash([]) },
    ]);

  const openCreate = () => {
    setEditing("create");
    setName("");
    setChosen([]);
    setModalError(null);
  };

  const openEdit = (client: ServiceClient) => {
    setEditing(client);
    setChosen(
      client.hyperspace_ids.map((id) => ({ label: hyperspaceName(id), value: id })),
    );
    setModalError(null);
  };

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["service-clients"] });

  const save = async () => {
    const ids = chosen.map((o) => o.value!).filter(Boolean);
    setBusy(true);
    setModalError(null);
    try {
      if (editing === "create") {
        const result = await api.createServiceClient(name.trim(), ids);
        setCreated(result);
      } else if (editing) {
        await api.updateServiceClient(editing.client_id, ids);
        notify("success", t("serviceClients.flashUpdated", { name: editing.name }));
      }
      setEditing(null);
      setSelected([]);
      refresh();
    } catch (e) {
      setModalError(errorText(e, t("serviceClients.saveFailed")));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    const target = selected[0];
    if (!target) return;
    setBusy(true);
    try {
      await api.deleteServiceClient(target.client_id);
      notify("success", t("serviceClients.flashDeleted", { name: target.name }));
      setSelected([]);
      refresh();
    } catch (e) {
      notify("error", errorText(e, t("serviceClients.deleteFailed")));
    } finally {
      setBusy(false);
      setConfirmDelete(false);
    }
  };

  const breadcrumbs = (
    <BreadcrumbGroup
      items={[
        { text: t("common.breadcrumbRoot"), href: "/" },
        { text: t("serviceClients.title"), href: "/service-clients" },
      ]}
      onFollow={(e) => {
        e.preventDefault();
        navigate(e.detail.href);
      }}
    />
  );

  if (caps.isLoading) {
    return <Spinner size="large" />;
  }
  if (!allowed) {
    const notFound = caps.error instanceof ApiError && caps.error.status === 404;
    return (
      <SpaceBetween size="l">
        {breadcrumbs}
        <Header variant="h1" description={t("serviceClients.description")}>
          {t("serviceClients.title")}
        </Header>
        <Alert type="info">
          {!caps.data?.enabled || notFound
            ? t("serviceClients.disabled")
            : t("serviceClients.adminsOnly")}
        </Alert>
      </SpaceBetween>
    );
  }

  const one = selected.length === 1;

  return (
    <SpaceBetween size="l">
      {breadcrumbs}
      <Flashbar items={flash} />
      <Table<ServiceClient>
        header={
          <Header
            variant="h1"
            counter={clients.data ? `(${clients.data.length})` : undefined}
            description={t("serviceClients.description")}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button disabled={!one || busy} onClick={() => openEdit(selected[0])}>
                  {t("serviceClients.editHyperspaces")}
                </Button>
                <Button disabled={!one || busy} onClick={() => setConfirmDelete(true)}>
                  {t("serviceClients.revoke")}
                </Button>
                <Button variant="primary" onClick={openCreate}>
                  {t("serviceClients.create")}
                </Button>
              </SpaceBetween>
            }
          >
            {t("serviceClients.title")}
          </Header>
        }
        loading={clients.isLoading}
        loadingText={t("serviceClients.loading")}
        items={clients.data ?? []}
        selectionType="single"
        selectedItems={selected}
        onSelectionChange={(e) => setSelected(e.detail.selectedItems)}
        trackBy="client_id"
        empty={
          <Box textAlign="center" color="inherit">
            <b>{t("serviceClients.emptyTitle")}</b>
            <Box variant="p" color="inherit">
              {t("serviceClients.emptyBody")}
            </Box>
          </Box>
        }
        columnDefinitions={[
          { id: "name", header: t("serviceClients.colName"), cell: (c) => c.name },
          {
            id: "client_id",
            header: t("serviceClients.colClientId"),
            cell: (c) => <Box variant="code">{c.client_id}</Box>,
          },
          {
            id: "hyperspaces",
            header: t("serviceClients.colHyperspaces"),
            cell: (c) => c.hyperspace_ids.map(hyperspaceName).join(", "),
          },
          {
            id: "created",
            header: t("serviceClients.colCreated"),
            cell: (c) =>
              [c.created_by, c.created_at ? new Date(c.created_at).toLocaleString() : null]
                .filter(Boolean)
                .join(" · "),
          },
        ]}
      />

      {/* Create / edit */}
      <Modal
        visible={editing !== null}
        onDismiss={() => setEditing(null)}
        header={
          editing === "create"
            ? t("serviceClients.createHeader")
            : t("serviceClients.editHeader", { name: editing ? (editing as ServiceClient).name : "" })
        }
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setEditing(null)}>
                {t("common.cancel")}
              </Button>
              <Button
                variant="primary"
                loading={busy}
                disabled={chosen.length === 0 || (editing === "create" && !name.trim())}
                onClick={save}
              >
                {editing === "create" ? t("serviceClients.create") : t("serviceClients.save")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {modalError && <Alert type="error">{modalError}</Alert>}
          {editing === "create" && (
            <FormField
              label={t("serviceClients.fieldName")}
              description={t("serviceClients.fieldNameHelp")}
            >
              <Input value={name} onChange={(e) => setName(e.detail.value)} />
            </FormField>
          )}
          <FormField
            label={t("serviceClients.fieldHyperspaces")}
            description={t("serviceClients.fieldHyperspacesHelp")}
          >
            <Multiselect
              selectedOptions={chosen}
              onChange={(e) => setChosen(e.detail.selectedOptions)}
              options={hyperspaceOptions}
              statusType={hyperspaces.isLoading ? "loading" : "finished"}
              placeholder={t("serviceClients.fieldHyperspacesPlaceholder")}
              filteringType="auto"
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      {/* Shown once: the secret and how to connect */}
      <Modal
        visible={created !== null}
        onDismiss={() => setCreated(null)}
        size="large"
        header={t("serviceClients.createdHeader", { name: created?.name ?? "" })}
        footer={
          <Box float="right">
            <Button variant="primary" onClick={() => setCreated(null)}>
              {t("serviceClients.done")}
            </Button>
          </Box>
        }
      >
        {created && (
          <SpaceBetween size="m">
            <Alert type="warning">{t("serviceClients.secretOnce")}</Alert>
            <FormField label={t("serviceClients.colClientId")}>
              <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <Box variant="code">{created.client_id}</Box>
                <CopyButton text={created.client_id} />
              </SpaceBetween>
            </FormField>
            <FormField label={t("serviceClients.clientSecret")}>
              <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <Box variant="code">{created.client_secret}</Box>
                <CopyButton text={created.client_secret} />
              </SpaceBetween>
            </FormField>
            <FormField
              label={t("serviceClients.basicCredentials")}
              description={t("serviceClients.basicCredentialsHelp")}
            >
              <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <Box variant="code">{created.basic_credentials}</Box>
                <CopyButton text={created.basic_credentials} />
              </SpaceBetween>
            </FormField>
            <FormField
              label={t("serviceClients.mcpJson")}
              description={t("serviceClients.mcpJsonHelp")}
            >
              <CodeBlock code={mcpServerJson(created.mcp_url)} language="json" />
            </FormField>
            <FormField
              label={t("serviceClients.oauthDetails")}
              description={t("serviceClients.oauthDetailsHelp")}
            >
              <CodeBlock
                code={`token_url = ${created.token_url ?? "-"}\nscope     = ${created.scope}`}
                language="text"
              />
            </FormField>
          </SpaceBetween>
        )}
      </Modal>

      {/* Revoke */}
      <Modal
        visible={confirmDelete}
        onDismiss={() => setConfirmDelete(false)}
        header={t("serviceClients.revokeHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setConfirmDelete(false)}>
                {t("common.cancel")}
              </Button>
              <Button variant="primary" loading={busy} onClick={remove}>
                {t("serviceClients.revoke")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {t("serviceClients.revokeBody", { name: selected[0]?.name ?? "" })}
      </Modal>
    </SpaceBetween>
  );
}
