from conshdlr import BendersLazyCuts
from benders import cria_master, cria_sub, resolve_master, resolve_sub, lowerBound
from leitura_arquivo import ler_instancia
from cria_lotes import cria_lotes
from output import configura_logger, salva_resultados_csv

from pyscipopt import quicksum
from pathlib import Path
import time


resultado_alns = None
# arquivo = Path(__file__).parent.parent / "Instancias" / "Instância Teste 15 jobs.txt"
    
caminho = Path(__file__).parent.parent / "Instancias"
arquivos = sorted(caminho.glob("*.txt"), key=lambda arquivo: arquivo.stat().st_size)

tempo_lotes = 300
tempo_max = 300
leva = 0

pasta_resultados = Path(__file__).parent.parent / "Resultados" / "Benders"
pasta_resultados.mkdir(parents=True, exist_ok=True)

pasta_instancia = (pasta_resultados / f"Resumo_Instancias")
pasta_instancia.mkdir(parents=True, exist_ok=True)
logger = configura_logger(pasta_instancia)

if not arquivos:
    print("Nenhuma instância encontrada.")

def uh_viavel(U, A, n_produtos):
    return all(sum(A[n][i] for n in U) == 1 for i in range(n_produtos))

init = time.monotonic()
while True:
    leva += 1
    if leva <= 1:
        for arquivo in arquivos:
        # if arquivo is not None:
            print(f"\nIniciando instância: {arquivo.name}")

            logger.info("Iniciando leitura de arquivo...")
            init_processo = time.monotonic()
            inst, peso, familia_produto, capacidade, tempo_proc, maquinas_familia, familia, produtos_por_familia = ler_instancia(arquivo)
            logger.info(f"Arquivo lido em {(time.monotonic() - init_processo):.4} segundos")

            logger.info("")

            logger.info("Iniciando geração de lotes...")
            init_processo = time.monotonic()
            try:
                (T, P, lotes_validos, A, maquinas, produtos, familia_lote) = cria_lotes(capacidade, peso, produtos_por_familia, tempo_proc, familia_produto, maquinas_familia, tempo_lotes)
            except TimeoutError as e:
                logger.warning(f"Processo interrompido: {e}")
                break

            fim_processo = time.monotonic() - init_processo
            logger.info(f"Lotes gerados em {fim_processo:.4} segundos")

            L = lowerBound(tempo_proc, produtos_por_familia, peso, maquinas_familia, capacidade)

            #==============================================================================================
            #Output Inicial ================================================================================

            logger.info("=" * 60)
            logger.info("MÉTODO DE BENDERS")
            logger.info("=" * 60)
            logger.info(f"Instância: {inst}")
            logger.info(f"Número de produtos: {len(produtos)}")
            logger.info(f"Número de máquinas: {len(maquinas)}")
            logger.info(f"Número de lotes válidos: {len(lotes_validos)}")
            logger.info(f"Número de famílias: {len(familia)}")
            logger.info("=" * 60)
            #=============================================================================

            inicio = time.monotonic()
            deadline = inicio + tempo_max

            master, X, theta = cria_master(lotes_validos, produtos, A, L, resultado_alns, T)
            melhor_Z = 0
            melhor_U = None
            melhor_Q = float("inf")
            cache_Q = {}
            cortes_loop = 0
            inicio_master_loop = time.monotonic()

            master.freeTransform()
            for n in range(len(X)):
                master.addCons(theta >= X[n]*T[n])

            #=============================================================================================
            # Loop Inicial ==============================================================================

            while time.monotonic() < deadline:

                resultado = resolve_master(master, X, theta, deadline)
                if resultado is None:
                    break
                Z, valor_theta, valor_x = resultado
                U = tuple(n for n, v in enumerate(valor_x) if v == 1)

                if not uh_viavel(U, A, len(produtos)):
                    # master convergiu para algo que não cobre todos os produtos
                    # (não deve acontecer com a restrição do master, mas defensivo)
                    break
                
                if U not in cache_Q:
                    sub, y, Cmax = cria_sub(maquinas, U, maquinas_familia, capacidade, T, P, familia_lote, resultado_alns)
                    cache_Q[U] = resolve_sub(sub, deadline)
                Q = cache_Q[U]

                if Z > melhor_Z:
                    melhor_Z = Z
                if Q < melhor_Q:
                    melhor_Q = Q
                    melhor_U = U

                gap = ((melhor_Q - melhor_Z)/melhor_Q) * 100
                fim_master_loop = time.monotonic()
                tempo_master_loop = fim_master_loop - inicio_master_loop

                logger.info(
                    f'''Tempo: {tempo_master_loop}
                        Z = {Z}
                        theta = {valor_theta} 
                        Q = {Q}
                        Gap = {gap:.2f}%
                        U = {U}
                        Número de lotes utilizados = {len(U)}
                        '''
                        )

                if Z >= Q - 1e-6 or gap <= 10 or tempo_master_loop > 0.10 * tempo_max:
                    break

                master.freeTransform()

                master.addCons(theta >= (Q - L) * (quicksum(X[n] for n in U) - quicksum(X[n] for n in range(len(lotes_validos)) if n not in U)) - (Q - L) * (len(U) - 1) + L)
                cortes_loop += 1
            #=====================================================================

            print(f"Loop Inicial finalizado em {tempo_master_loop:.4f} segundos")
            print("")
            print("Iniciando ConsHdlr...")

            if resultado_alns == None:
                resultado_alns = melhor_Q

            cortes_lazy = None
            resultado = None

            if time.monotonic() < deadline:

                master.freeTransform()

                cortes_lazy = BendersLazyCuts(
                    master, X, theta, lotes_validos, maquinas, maquinas_familia,
                    capacidade, T, P, familia_lote, max(L, melhor_Z), logger, min(resultado_alns, melhor_Q), cache_Q, deadline
                )
                master.includeConshdlr(
                    cortes_lazy, "BendersLazyCuts", "cortes de Benders gerados sob demanda (lazy constraints)",
                    sepapriority=0, enfopriority=-10, chckpriority=-10,
                    sepafreq=-1, propfreq=-1, eagerfreq=-1, maxprerounds=0,
                    delaysepa=False, delayprop=False, needscons=False,
                )

                resultado = resolve_master(master, X, theta, deadline)
            
            numero_cortes = cortes_lazy.numero_cortes if cortes_lazy is not None else 0
            lower_bound = cortes_lazy.cache_LB if cortes_lazy is not None else melhor_Z
            upper_bound = cortes_lazy.cache_UB if cortes_lazy is not None else melhor_Q

            if resultado is not None:
                Z, valor_theta, valor_x = resultado
                U_final = tuple(n for n, v in enumerate(valor_x) if v == 1)
                if uh_viavel(U_final, A, len(produtos)):
                    if U_final not in cache_Q:
                        sub, _, _ = cria_sub(maquinas, U_final, maquinas_familia,
                                             capacidade, T, P, familia_lote, resultado_alns)
                        cache_Q[U_final] = resolve_sub(sub, deadline)
                    Q_final = cache_Q[U_final]
                    if Q_final is not None and Q_final < melhor_Q:
                        melhor_Q = Q_final
                        melhor_U = U_final

            if cortes_lazy is not None and cortes_lazy.cache_UB_U is not None:
                if uh_viavel(cortes_lazy.cache_UB_U, A, len(produtos)) \
                   and cortes_lazy.cache_UB < melhor_Q:
                    melhor_Q = cortes_lazy.cache_UB
                    melhor_U = cortes_lazy.cache_UB_U

            else:

                numero_cortes = 0
                lower_bound = melhor_Z
                upper_bound = melhor_Q

            tempo_total = time.monotonic() - inicio

            if melhor_U is not None:

                lotes_finais = list(melhor_U)

                logger.info("Solução viável encontrada")
                logger.info(f"Cmax = {melhor_Q:.2f}")
                logger.info(f"Lotes selecionados: {lotes_finais}")
                logger.info(f"Número de lotes = {len(lotes_finais)}")

            else:

                lotes_finais = []

                logger.warning("Nenhuma solução viável encontrada.")
            #===================================================================================================
            #Output Final =======================================================================================

            logger.info("") 
            logger.info("=" * 60) 
            logger.info("RESULTADO FINAL") 
            logger.info("=" * 60) 
            logger.info(f"Melhor Solução: " f"theta = {melhor_Z:.2f}, " f"Q = {melhor_Q:.2f}, " f"GAP = {cortes_lazy.cache_GAP:.2f}%") 
            logger.info(f"Lotes selecionados: {lotes_finais}") 
            logger.info(f"Número de lotes = {len(lotes_finais)}")
            # logger.info(f"Número de iterações = {iteracao}")
            logger.info(f"Número de cortes = {numero_cortes + cortes_loop}")
            logger.info(f"Tempo total = {tempo_total:.4f} segundos")
            arquivo_csv = (pasta_resultados / "resultados.csv")
            dados_resultado = {
                "instancia": arquivo,
                "produtos": len(produtos),
                "maquinas": len(maquinas),
                "familias": len(familia),
                "lotes_validos": len(lotes_validos),
                "pre-processamento": fim_processo,
                "cortes": numero_cortes,
                "theta": round(valor_theta, 6),
                "Q": round(Q, 6),
                "tempo_segundos": round(tempo_total, 6),
                "numero_lotes": len(lotes_finais),
                "lotes_selecionados": str(lotes_finais),
                "Lower Bound": str(lower_bound),
                "Upper Bound": str(upper_bound),
                "Gap": str(cortes_lazy.cache_GAP)}

            salva_resultados_csv(arquivo_csv, dados_resultado)
            logger.info(f"Resultados salvos em: " f"{arquivo_csv.name}")
            logger.info("")
            logger.info("Execução finalizada.")

    else:
        fim = time.monotonic() - init
        print(f"Operação finalizada com sucesso em {fim/3600:.0f} horas e {(fim % 3600)*60:.0f} minutos")
        break
