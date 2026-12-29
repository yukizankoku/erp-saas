import type { ApiClient, components } from "@erp/api-client";

export type Definition = components["schemas"]["DefinitionRead"];
export type DefinitionPage = components["schemas"]["DefinitionPage"];
export type DefinitionCreate = components["schemas"]["DefinitionCreate"];
export type DefinitionUpdate = components["schemas"]["DefinitionUpdate"];
export type DefinitionUsage = components["schemas"]["DefinitionUsage"];
export type FieldModelList = components["schemas"]["FieldModelList"];
export type FieldModel = components["schemas"]["FieldModelRead"];

const PAGE_SIZE = 200;
const versioned = (d: Definition) => ({ path: { definition_id: d.id }, header: { "If-Match": `"${d.version}"` } });

/** Klien tipis `/api/v1/fields`; `X-Company-Id` dikirim klien API. Non-2xx dilempar sebagai `ApiError`. */
export function createFieldsApi(client: ApiClient["client"]) {
  return {
    async models(): Promise<FieldModelList> {
      const { data } = await client.GET("/api/v1/fields/models");
      return data!; // non-2xx sudah dilempar klien
    },
    async list(modelKey: string, page: number): Promise<DefinitionPage> {
      const { data } = await client.GET("/api/v1/fields/definitions", {
        params: { query: { model_key: modelKey, page, page_size: PAGE_SIZE } },
      });
      return data!;
    },
    async get(id: string): Promise<Definition> {
      const { data } = await client.GET("/api/v1/fields/definitions/{definition_id}", { params: { path: { definition_id: id } } });
      return data!;
    },
    async usage(id: string): Promise<DefinitionUsage> {
      const { data } = await client.GET("/api/v1/fields/definitions/{definition_id}/usage", { params: { path: { definition_id: id } } });
      return data!;
    },
    async create(body: DefinitionCreate): Promise<Definition> {
      const { data } = await client.POST("/api/v1/fields/definitions", { body });
      return data!;
    },
    async update(row: Definition, body: DefinitionUpdate): Promise<Definition> {
      const { data } = await client.PATCH("/api/v1/fields/definitions/{definition_id}", { params: versioned(row), body });
      return data!;
    },
    async remove(row: Definition): Promise<void> {
      await client.DELETE("/api/v1/fields/definitions/{definition_id}", { params: versioned(row) });
    },
  };
}
export type FieldsApi = ReturnType<typeof createFieldsApi>;
