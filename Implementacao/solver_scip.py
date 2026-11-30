#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Solver exato (MIP) para o problema de sequenciamento de lotes em máquinas paralelas
com famílias incompatíveis, baseado no modelo do TCC (Trindade, 2024).
Implementação com PySCIPOpt.
"""

import re
from pyscipopt import Model, quicksum

# =============================================================================
# 1. Leitura da instância
# =============================================================================

def read_instance(filepath):
    """
    Lê o arquivo de instância no formato:
    NÚMERO DE PRODUTOS: ...
    NÚMERO DE MÁQUINAS: ...
    NÚMERO DE FAMÍLIAS: ...
    ...
    Retorna um dicionário com os dados.
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    # Remove linhas de separação e espaços extras
    lines = [ln.strip() for ln in content.splitlines() if ln.strip() and not ln.strip().startswith('---')]

    data = {}
    jobs = []
    machines = []
    families = []

    # Expressões regulares para capturar as seções
    # Número de produtos, máquinas e famílias
    m = re.search(r'NÚMERO DE PRODUTOS:\s*(\d+)', content)
    if m: data['n_jobs'] = int(m.group(1))
    m = re.search(r'NÚMERO DE MÁQUINAS:\s*(\d+)', content)
    if m: data['n_machines'] = int(m.group(1))
    m = re.search(r'NÚMERO DE FAMÍLIAS:\s*(\d+)', content)
    if m: data['n_families'] = int(m.group(1))

    # Produtos: nome/peso/família
    for line in lines:
        if '/' in line and line.count('/') == 2 and not line.startswith('FAMÍLIA'):
            parts = line.split('/')
            if len(parts) == 3:
                try:
                    nome = parts[0].strip()
                    peso = float(parts[1].strip().replace(',', '.'))
                    fam = int(parts[2].strip())
                    jobs.append({'name': nome, 'weight': peso, 'family': fam})
                except ValueError:
                    pass

    # Máquinas: nome/capacidade
    in_machines = False
    for line in lines:
        if line.startswith('MÁQUINAS/CAPACIDADE'):
            in_machines = True
            continue
        if in_machines and '/' in line and line.count('/') == 1:
            parts = line.split('/')
            nome = parts[0].strip()
            cap = float(parts[1].strip().replace(',', '.'))
            machines.append({'name': nome, 'capacity': cap})
        elif in_machines and line.startswith('FAMÍLIA'):
            break

    # Famílias: id/tempo/máquinas compatíveis
    in_families = False
    for line in lines:
        if line.startswith('FAMÍLIA/TEMPO'):
            in_families = True
            continue
        if in_families and '/' in line:
            parts = line.split('/')
            if len(parts) >= 3:
                fam_id = int(parts[0].strip())
                proc_time = float(parts[1].strip().replace(',', '.'))
                comp_machines = [s.strip() for s in parts[2].split(',')]
                families.append({
                    'id': fam_id,
                    'proc_time': proc_time,
                    'machines': comp_machines
                })

    data['jobs'] = jobs
    data['machines'] = machines
    data['families'] = families

    # Validação básica
    assert len(jobs) == data.get('n_jobs', len(jobs)), "Número de jobs inconsistente"
    assert len(machines) == data.get('n_machines', len(machines)), "Número de máquinas inconsistente"
    assert len(families) == data.get('n_families', len(families)), "Número de famílias inconsistente"

    return data

# =============================================================================
# 2. Modelo MIP com SCIP
# =============================================================================

def build_and_solve(instance, time_limit=300, verbose=True):
    """
    Constrói e resolve o modelo MIP.
    instance: dicionário retornado por read_instance.
    time_limit: limite de tempo em segundos.
    """
    jobs = instance['jobs']
    machines = instance['machines']
    families = instance['families']

    n_jobs = len(jobs)
    n_machines = len(machines)
    n_families = len(families)

    # Índices: jobs 0..n_jobs-1, máquinas 0..n_machines-1, famílias 0..n_families-1
    # Mapeamento família -> id interno (0-based)
    fam_id_to_idx = {f['id']: idx for idx, f in enumerate(families)}
    # Para cada job, índice da família
    job_family_idx = [fam_id_to_idx[j['family']] for j in jobs]
    # Para cada família, conjunto de máquinas compatíveis (índices)
    # Mapeamento nome máquina -> índice
    mach_name_to_idx = {m['name']: idx for idx, m in enumerate(machines)}
    family_compatible_machines = []
    for f in families:
        comp = [mach_name_to_idx[name] for name in f['machines'] if name in mach_name_to_idx]
        family_compatible_machines.append(comp)

    # Pesos e capacidades
    s_j = [j['weight'] for j in jobs]
    S_m = [m['capacity'] for m in machines]
    P_f = [f['proc_time'] for f in families]

    # Número máximo de lotes por máquina: no pior caso, um job por lote.
    # Para simplificar, usamos K_m = {0, ..., n_jobs - 1} para todas as máquinas.
    # O modelo forçará o preenchimento sequencial (restrição 7) e lotes vazios não afetam o makespan.
    K_m = list(range(n_jobs))  # índices 0..n_jobs-1

    model = Model("Lavanderia_Batch_Machines")

    # -------------------------------------------------------------------------
    # Variáveis de decisão
    # -------------------------------------------------------------------------
    # x[j, k, m] = 1 se job j for alocado ao lote k da máquina m
    x = {}
    for j in range(n_jobs):
        for m in range(n_machines):
            for k in K_m:
                x[j, k, m] = model.addVar(vtype="B", name=f"x_{j}_{k}_{m}")

    # y[k, m, f] = 1 se lote k da máquina m for designado para a família f
    y = {}
    for m in range(n_machines):
        for k in K_m:
            for f in range(n_families):
                y[k, m, f] = model.addVar(vtype="B", name=f"y_{k}_{m}_{f}")

    # Cmax: makespan
    cmax = model.addVar(vtype="C", name="Cmax", lb=0)

    # -------------------------------------------------------------------------
    # Restrições
    # -------------------------------------------------------------------------

    # (1) Cada job é processado exatamente uma vez
    for j in range(n_jobs):
        model.addCons(
            quicksum(x[j, k, m] for m in range(n_machines) for k in K_m) == 1,
            name=f"assign_job_{j}"
        )

    # (2) Capacidade física de cada lote ativado
    for m in range(n_machines):
        for k in K_m:
            model.addCons(
                quicksum(s_j[j] * x[j, k, m] for j in range(n_jobs))
                <= S_m[m] * quicksum(y[k, m, f] for f in range(n_families)),
                name=f"capacity_m{m}_k{k}"
            )

    # (3) No máximo uma família por lote
    for m in range(n_machines):
        for k in K_m:
            model.addCons(
                quicksum(y[k, m, f] for f in range(n_families)) <= 1,
                name=f"one_family_m{m}_k{k}"
            )

    # (4) Job só pode ser alocado a lote da sua família
    for j in range(n_jobs):
        fam_j = job_family_idx[j]
        for m in range(n_machines):
            for k in K_m:
                model.addCons(
                    x[j, k, m] <= y[k, m, fam_j],
                    name=f"family_link_j{j}_m{m}_k{k}"
                )

    # (5) Definição do makespan
    for m in range(n_machines):
        model.addCons(
            cmax >= quicksum(P_f[f] * y[k, m, f] for k in K_m for f in range(n_families)),
            name=f"makespan_m{m}"
        )

    # (6) Lotes em máquinas não compatíveis com a família são proibidos
    for f in range(n_families):
        comp_machs = family_compatible_machines[f]
        for m in range(n_machines):
            if m not in comp_machs:
                for k in K_m:
                    model.addCons(
                        y[k, m, f] == 0,
                        name=f"incompat_f{f}_m{m}_k{k}"
                    )

    # (7) Quebra de simetria: preenchimento sequencial dos lotes
    for m in range(n_machines):
        for k in range(len(K_m) - 1):
            model.addCons(
                quicksum(y[k, m, f] for f in range(n_families))
                >= quicksum(y[k + 1, m, f] for f in range(n_families)),
                name=f"symmetry_m{m}_k{k}"
            )

    # -------------------------------------------------------------------------
    # Função objetivo (8)
    # -------------------------------------------------------------------------
    model.setObjective(cmax, sense="minimize")

    # -------------------------------------------------------------------------
    # Resolução
    # -------------------------------------------------------------------------
    model.setParam("limits/time", time_limit)
    if not verbose:
        model.hideOutput()

    model.optimize()

    # -------------------------------------------------------------------------
    # Extração da solução
    # -------------------------------------------------------------------------
    status = model.getStatus()
    print(f"\nStatus: {status}")

    if status in ("optimal", "timelimit", "gaplimit"):
        obj_val = model.getObjVal()
        print(f"Makespan (Cmax) = {obj_val:.2f}")

        # Recuperar alocação
        # Para cada máquina, listar lotes ativos e jobs atribuídos
        print("\n--- Alocação de lotes ---")
        for m in range(n_machines):
            print(f"\nMáquina {machines[m]['name']} (capacidade {S_m[m]})")
            for k in K_m:
                # Verificar se o lote está ativo (alguma família designada)
                fam_active = None
                for f in range(n_families):
                    if model.getVal(y[k, m, f]) > 0.5:
                        fam_active = f
                        break
                if fam_active is None:
                    continue  # lote vazio
                jobs_in_lote = []
                peso_total = 0.0
                for j in range(n_jobs):
                    if model.getVal(x[j, k, m]) > 0.5:
                        jobs_in_lote.append(jobs[j]['name'])
                        peso_total += s_j[j]
                fam_info = families[fam_active]
                print(f"  Lote {k}: família {fam_info['id']} "
                      f"(tempo {fam_info['proc_time']} min, "
                      f"peso {peso_total:.2f}/{S_m[m]}) "
                      f"jobs: {jobs_in_lote}")

        # Tempo de processamento por máquina
        print("\n--- Tempo de processamento por máquina ---")
        for m in range(n_machines):
            t_m = sum(P_f[f] * model.getVal(y[k, m, f])
                      for k in K_m for f in range(n_families))
            print(f"  Máquina {machines[m]['name']}: {t_m:.2f} min")

    else:
        print("Nenhuma solução factível encontrada dentro do limite.")

    return model, x, y, cmax


# =============================================================================
# 3. Execução principal
# =============================================================================

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Uso: python solver_scip.py <arquivo_de_instancia.txt> [limite_segundos]")
        sys.exit(1)

    filepath = sys.argv[1]
    time_limit = float(sys.argv[2]) if len(sys.argv) > 2 else 300.0

    print(f"Lendo instância: {filepath}")
    instance = read_instance(filepath)

    print(f"Jobs: {len(instance['jobs'])}")
    print(f"Máquinas: {len(instance['machines'])}")
    print(f"Famílias: {len(instance['families'])}")

    model, x, y, cmax = build_and_solve(instance, time_limit=time_limit, verbose=True)